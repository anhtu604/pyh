import json
import os
import threading
from http.client import HTTPConnection

import pytest

from healthvideo import cli
from healthvideo.storage.files import read_yaml
from healthvideo.workflows import dashboard, factory
from tests.helpers import (
    create_v2_project_fixture,
    legacy_doctor_question,
    read_hold_yaml,
    write_block_fixture,
    write_hold_yaml,
)


@pytest.fixture
def server(tmp_path, monkeypatch):
    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: tmp_path / 'config' / 'approver-pin.json')
    calls: list[str] = []
    actions = {
        'factory/start': lambda: calls.append('start') or 'started',
        'factory/stop': lambda: calls.append('stop') or 'stopped',
        'review/open': lambda: calls.append('review') or 'opened',
        'project/packet': lambda slug, body: calls.append(f'packet:{slug}') or 'packet',
    }
    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=lambda: ['codex'], actions=actions)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, project, calls
    srv.shutdown()
    srv.server_close()


def request(srv, method, path, *, headers=None):
    port = srv.server_address[1]
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request(method, path, headers={'Host': f'127.0.0.1:{port}', **(headers or {})})
    response = conn.getresponse()
    body = response.read().decode('utf-8')
    conn.close()
    return response.status, body


def test_series_topic_and_publication_routes(server, monkeypatch):
    from types import SimpleNamespace

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.queue import (
        DEFAULT_DISTRIBUTION,
        SERIES_DISTRIBUTION,
        TIKTOK_FULL_DISTRIBUTION,
    )
    from healthvideo.domain.topic import TopicDossier
    from healthvideo.storage.files import write_text_atomic
    from healthvideo.workflows import channel_publishing, researcher
    from healthvideo.workflows.gate_review import approve_gate
    from healthvideo.workflows.package import package_project
    from tests.helpers import submit_video_fixture
    from tests.workflows.test_produce_long_form import (
        REVIEWED_AT,
        produce_series_fixture,
    )

    srv, legacy, _ = server
    root = srv.root
    body = {'slug': 'series-added', 'title': 'Fixture chủ đề', 'question': 'Câu hỏi thử?'}
    route = '/api/topics/add'
    assert post_json(srv, route, {**body, 'distribution': 'invalid'})[0] == 400
    status, added = post_json(srv, route, {**body, 'distribution': SERIES_DISTRIBUTION})
    assert status == 200, added
    assert added['distribution'] == SERIES_DISTRIBUTION

    status, added_tt = post_json(
        srv, route, {**body, 'slug': 'tiktok-full-added', 'distribution': TIKTOK_FULL_DISTRIBUTION},
    )
    assert status == 200, added_tt
    assert added_tt['distribution'] == TIKTOK_FULL_DISTRIBUTION

    dossier = TopicDossier.model_validate({**body, 'slug': 'series-promoted'})
    researcher.save_dossier(root, dossier)
    status, promoted = post_json(srv, '/api/research/promote',
                                 {'slug': dossier.slug, 'distribution': SERIES_DISTRIBUTION})
    assert status == 200, promoted
    assert promoted['entry']['distribution'] == SERIES_DISTRIBUTION
    dossier_tt = TopicDossier.model_validate({**body, 'slug': 'tiktok-full-promoted'})
    researcher.save_dossier(root, dossier_tt)
    status, promoted_tt = post_json(srv, '/api/research/promote',
                                    {'slug': dossier_tt.slug, 'distribution': TIKTOK_FULL_DISTRIBUTION})
    assert status == 200, promoted_tt
    assert promoted_tt['entry']['distribution'] == TIKTOK_FULL_DISTRIBUTION
    _, raw = request(srv, 'GET', '/api/topics')
    assert {item['slug']: item['distribution'] for item in json.loads(raw)['entries']} == {
        'series-added': SERIES_DISTRIBUTION,
        'tiktok-full-added': TIKTOK_FULL_DISTRIBUTION,
        'series-promoted': SERIES_DISTRIBUTION,
        'tiktok-full-promoted': TIKTOK_FULL_DISTRIBUTION,
    }

    project, _ = produce_series_fixture(root / 'fixture', monkeypatch)
    slug = read_yaml(project / 'project.yaml')['slug']
    project = project.rename(root / 'projects' / slug)
    submit_video_fixture(project)
    approve_gate(project, GateKind.VIDEO, reviewer='BS fixture', now=REVIEWED_AT)
    published = package_project(project)
    package_parts = read_yaml(published / 'series.yaml')['parts']
    fake_connections = SimpleNamespace(connection_status=lambda _: {
        'youtube': {'account_id': 'yt', 'connected': True},
        'tiktok': {'account_id': 'tt', 'connected': True},
    })
    monkeypatch.setattr(channel_publishing, '_connections', lambda: fake_connections)
    monkeypatch.setattr(channel_publishing, '_tt', lambda *_: pytest.fail('GET must be a local read'))
    receipt = {
        'platform': 'youtube', 'slug': slug, 'clip_id': 'CL01', 'account': {'id': 'yt'},
        'sha256': channel_publishing.sha256_file(published / 'clips/CL01.mp4'), 'status': 'posted',
    }
    receipt_path = root / 'topics/channel-publications/test.json'
    write_text_atomic(receipt_path, json.dumps(receipt))

    status, raw = request(srv, 'GET', '/api/overview')
    assert status == 200, raw
    assert {item['slug']: item['distribution'] for item in json.loads(raw)['projects']} == {
        legacy.name: DEFAULT_DISTRIBUTION, slug: SERIES_DISTRIBUTION,
    }
    status, raw = request(srv, 'GET', f'/api/project/{slug}/series')
    assert status == 200, raw
    data = json.loads(raw)
    assert data['stage'] == 'rendered'
    assert data['revision'] == '001'
    assert [(p['series_index'], p['title']) for p in data['parts']] == [(1, package_parts[0]['title']),
                                                                     (2, package_parts[1]['title'])]
    first, second = data['parts']
    assert all(20 <= part['duration_seconds'] <= 180 for part in data['parts'])
    assert first['publication']['youtube'] == {'status': 'posted', 'warnings': []}
    assert second['publication']['youtube'] == {'status': 'not_posted', 'warnings': []}
    assert 'Phần 1/2' in second['publication']['tiktok']['warnings'][0]
    assert json.loads(receipt_path.read_text(encoding='utf-8')) == receipt
    assert json.loads(request(srv, 'GET', f'/api/project/{legacy.name}/series')[1])['parts'] == []
    assert request(srv, 'GET', '/api/project/unknown/series')[0] == 404


def test_api_dev_tickets(server):
    from healthvideo.workflows.incidents import Incident, Target, open_ticket

    srv, project, _ = server
    path = open_ticket(srv.root, project.name, Incident("001", "produce", "test", Target(), "",
                                                      "code_defect"), cause="Fixture cause")
    status, body = request(srv, 'GET', '/api/dev-tickets')
    assert status == 200
    opened = read_yaml(path)['opened_at']
    assert json.loads(body) == {'open': [{'id': path.stem, 'slug': project.name, 'code': 'test',
                                        'summary': 'Fixture cause', 'opened_at': opened}], 'count': 1}
    status, body = request(srv, 'GET', '/api/overview')
    assert status == 200
    assert json.loads(body)['projects'][0]['awaiting_dev'] == {
        'ticket_id': path.stem, 'summary': 'Fixture cause', 'opened_at': opened}


def test_status_reports_gate_stage_and_agents(server):
    srv, project, _ = server
    status, body = request(srv, 'GET', '/api/status')
    data = json.loads(body)
    assert status == 200
    assert data['factory'] == {'running': False, 'pid': None}
    assert data['agents'] == ['codex']
    assert data['waiting'] == 1
    item = data['projects'][0]
    assert item['slug'] == project.name
    assert item['gate'] == 'medical'
    assert data['stages'][item['stage']] == 'Duyệt y khoa'


def test_project_code_is_consistent_in_status_overview_and_detail(server):
    srv, project, _ = server
    before = (project / 'project.yaml').read_bytes()
    codes = []
    for route, collection in [('/api/status', 'projects'), ('/api/overview', 'projects'),
                              (f'/api/project/{project.name}/bundle', None)]:
        status, body = request(srv, 'GET', route)
        assert status == 200
        payload = json.loads(body)
        item = next(p for p in payload[collection] if p['slug'] == project.name) if collection else payload
        codes.append(item['code'])
        assert item['slug'] == project.name
    assert codes == ['PYH-001'] * 3
    assert (project / 'project.yaml').read_bytes() == before


def test_index_embeds_token(server):
    srv, _, _ = server
    status, body = request(srv, 'GET', '/')
    assert status == 200
    assert "let TOKEN = 'tok'" in body or "const TOKEN = 'tok'" in body
    assert '__TOKEN__' not in body
    reopen_form = body.split('<form id="ops-reopen"', 1)[1].split('</form>', 1)[0]
    assert 'name="pin" type="password"' in reopen_form
    assert "pin:f.get('pin')" in body


def test_post_requires_token(server):
    srv, _, calls = server
    status, _ = request(srv, 'POST', '/api/factory/start')
    assert status == 403
    assert calls == []


def test_voice_preview_requires_token_and_current_revision(server, monkeypatch):
    from healthvideo.workflows import voice_preview

    srv, project, _ = server
    calls = []
    monkeypatch.setattr(voice_preview, 'voice_preview',
                        lambda project, lines: calls.append(lines) or {
                            'provider': 'voicestudio', 'duration_ms': 1234, 'lines': [],
                        })
    route = f'/api/project/{project.name}/voice-preview'
    assert request(srv, 'POST', route)[0] == 403
    assert not calls

    def submit(payload):
        port = srv.server_address[1]
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('POST', route, body=json.dumps(payload), headers={
            'Host': f'127.0.0.1:{port}', 'X-Dashboard-Token': 'tok',
            'Content-Type': 'application/json',
        })
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    assert submit({'revision': '000', 'line_ids': ['N1']})[0] == 400
    assert not calls
    status, result = submit({'revision': '001', 'line_ids': ['N1']})
    assert status == 200 and result['duration_ms'] == 1234
    assert calls == [['N1']]
    status, html = request(srv, 'GET', '/')
    assert status == 200 and 'Nghe thử giọng (máy)' in html


def test_foreign_host_rejected(server):
    srv, _, calls = server
    port = srv.server_address[1]
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request('POST', '/api/factory/start', headers={'Host': 'evil.example', 'X-Dashboard-Token': 'tok'})
    assert conn.getresponse().status == 403
    conn.close()
    assert calls == []


def test_actions_dispatch_with_token(server):
    srv, project, calls = server
    headers = {'X-Dashboard-Token': 'tok'}
    assert request(srv, 'POST', '/api/factory/start', headers=headers)[0] == 200
    assert request(srv, 'POST', '/api/review/open', headers=headers)[0] == 200
    assert request(srv, 'POST', f'/api/project/{project.name}/packet', headers=headers)[0] == 200
    assert request(srv, 'POST', '/api/review/approve', headers=headers)[0] == 404
    assert calls == ['start', 'review', f'packet:{project.name}']


@pytest.fixture
def gate(tmp_path, monkeypatch):
    from healthvideo.approver_pin import set_pin

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    pin = tmp_path / 'config' / 'approver-pin.json'
    set_pin('918273', path=pin)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: pin)
    monkeypatch.setattr(factory, 'running_pid', lambda _: 123)
    rev = read_yaml(project / 'project.yaml')['active_revision']
    return tmp_path, project, rev


def _decide(gate, limiter=None, **body):
    root, project, rev = gate
    payload = {'revision': rev, 'reviewer': 'Tu', **body}
    return dashboard.decide(root, project, payload, limiter=limiter or dashboard.PinLimiter())


def test_decide_wrong_pin_never_mutates(gate):
    with pytest.raises(PermissionError):
        _decide(gate, action='approve', pin='000000')
    assert read_yaml(gate[1] / 'project.yaml')['state'] == 'awaiting_medical_review'


def test_card_decide_wrong_pin_changes_nothing(gate):
    from tests.workflows.test_decision_card import decision, report
    root, project, _ = gate
    report(project, decisions=[decision()])
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    limiter = dashboard.PinLimiter()
    with pytest.raises(PermissionError):
        _decide(gate, limiter, action='card', choices={'D1': 'b'}, other='', pin='000000')
    assert limiter.failures == 1
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('kind', ['medical', 'video'])
def test_card_send_fix_rejects_to_draft(gate, kind):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows.decision_card import card
    from tests.workflows.test_decision_card import decision, report
    _, project, rev = gate
    data = read_yaml(project / 'project.yaml')
    data['state'] = f'awaiting_{kind}_review'
    write_yaml_atomic(project / 'project.yaml', data)
    report(project, gate=kind, decisions=[decision()])
    _decide(gate, action='card', choices={'D1': 'b'}, pin='918273')
    data = read_yaml(project / 'project.yaml')
    assert data['state'] == ('needs_medical_revision' if kind == 'medical' else 'needs_production_revision')
    assert data['side_state']['resume_state'] == ('draft_ready' if kind == 'medical' else 'production_in_progress')
    rejection = next((project / 'revisions' / rev / 'reviews' / kind).glob('*-rejected.yaml'))
    assert read_yaml(rejection)['reason'] == 'D1 (N14) → b: Nói rõ hơn'
    assert not (project / 'revisions' / rev / f'reviews/{kind}-approval.yaml').exists()
    # A fresh critic pass, rather than the old round, supplies the follow-up card.
    data['state'] = f'awaiting_{kind}_review'
    data['side_state'] = None
    write_yaml_atomic(project / 'project.yaml', data)
    assert card(project)['followup'] is None
    report(project, gate=kind)
    assert 'Đã sửa theo D1=b' in card(project)['followup']


def test_card_all_keep_records_choices_in_approval(gate):
    from tests.workflows.test_decision_card import decision, report
    line_id = read_yaml(gate[1] / 'revisions/001/script/script.yaml')['lines'][0]['id']
    report(gate[1], decisions=[decision(line_id)], preserve_script=True)
    _decide(gate, action='card', choices={'D1': 'a'}, pin='918273')
    approval = read_yaml(gate[1] / 'revisions/001/reviews/medical-approval.yaml')
    assert approval['note'] == f'D1 ({line_id}) → a: Giữ nguyên'


@pytest.mark.parametrize('other', ['', 'L01: Sửa cách diễn đạt'])
def test_card_preserves_existing_draft_comments(gate, other):
    root, project, _ = gate
    dashboard.save_comment(root, project.name, 'chung', 'Góp ý cần giữ lại')
    _decide(gate, action='card', choices={}, other=other, pin='918273')
    rev = project / 'revisions/001'
    if other:
        record = read_yaml(next((rev / 'reviews/medical').glob('*-rejected.yaml')))
        assert 'Góp ý cần giữ lại' in record['reason']
    else:
        assert 'Góp ý cần giữ lại' in read_yaml(rev / 'reviews/medical-approval.yaml')['note']


def test_card_get_route(server):
    srv, project, _ = server
    status, body = request(srv, 'GET', f'/api/projects/{project.name}/card')
    assert status == 200
    assert json.loads(body)['decisions'] == []
    assert request(srv, 'GET', '/api/projects/missing/card')[0] == 404


def test_decide_locks_after_repeated_wrong_pins(gate):
    limiter = dashboard.PinLimiter(clock=lambda: 1000.0)
    for _ in range(dashboard.MAX_PIN_FAILURES):
        with pytest.raises(PermissionError):
            _decide(gate, limiter, action='approve', pin='000000')
    with pytest.raises(PermissionError, match='quá nhiều'):
        _decide(gate, limiter, action='approve', pin='918273')
    assert read_yaml(gate[1] / 'project.yaml')['state'] == 'awaiting_medical_review'


def test_decide_refuses_stale_revision(gate):
    root, project, _ = gate
    with pytest.raises(ValueError, match='Revision'):
        dashboard.decide(root, project, {'revision': 'old', 'action': 'approve', 'pin': '918273'},
                         limiter=dashboard.PinLimiter())


def test_decide_approve_with_pin(gate):
    message = _decide(gate, action='approve', pin='918273')
    assert 'Đã duyệt' in message
    assert read_yaml(gate[1] / 'project.yaml')['state'] == 'medically_approved'


def test_decide_restarts_stopped_factory_without_acceptance_standards(gate, monkeypatch):
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    calls = []
    monkeypatch.setattr(factory, 'start_background', lambda root: calls.append(root))
    message = _decide(gate, action='approve', pin='918273')
    assert 'Đã duyệt' in message
    assert 'Đã bật xưởng' in message
    assert len(calls) == 1


def test_decide_reject_requires_reason_and_records_it(gate):
    with pytest.raises(ValueError, match='lý do'):
        _decide(gate, action='reject', pin='918273')
    _decide(gate, action='reject', reason='Cắt đuôi L01', resume=1, pin='918273')
    data = read_yaml(gate[1] / 'project.yaml')
    assert data['state'] == 'needs_medical_revision'
    assert data['side_state']['resume_state'] == 'draft_ready'


def test_decide_pronunciation_only_on_video_gate(gate):
    with pytest.raises(ValueError, match='video'):
        _decide(gate, action='approve_pronunciation', pin='918273')


def test_dashboard_never_changes_gate_state(server):
    srv, project, _ = server
    for path in ('/api/status', '/'):
        request(srv, 'GET', path)
    assert read_yaml(project / 'project.yaml')['state'] == 'awaiting_medical_review'


def test_review_console_runs_duyet_in_new_console(tmp_path):
    captured = {}
    dashboard.open_review_console(tmp_path, popen=lambda argv, **kw: captured.update(argv=argv, kw=kw))
    assert '"duyet"' in captured['argv'][2]
    assert captured['argv'][-1] == str(tmp_path.resolve())
    assert not any('pin' in key.lower() for key in captured['kw']['env'])


def test_running_agents_reads_verified_marker_and_allows_live_chat_when_stopped(tmp_path, monkeypatch):
    from healthvideo.process import process_token

    gout_marker = tmp_path / 'topics' / 'logs' / 'gout' / dashboard.RUNNING_MARKER
    gout_marker.parent.mkdir(parents=True)
    # Legacy 2-line marker without identity must not be trusted as busy forever.
    gout_marker.write_text('codex\n2026-10-24T00:00:00\n', encoding='utf-8')
    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    assert dashboard.running_agents(tmp_path) == []

    # Recycled PID (same PID, wrong creation token) must also be rejected.
    bad_ident = json.dumps({'job_id': 'j0', 'pid': os.getpid(), 'process_token': 'win:recycled',
                            'started_at': '2026-11-14T00:00:00+00:00'})
    gout_marker.write_text(f'codex\n2026-11-14T00:00:00+00:00\n{bad_ident}\n', encoding='utf-8')
    assert dashboard.running_agents(tmp_path) == []

    # Verified live chat marker works even when the factory daemon is stopped.
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    chat_marker = tmp_path / 'topics' / 'logs' / 'chat' / dashboard.RUNNING_MARKER
    chat_marker.parent.mkdir(parents=True)
    live_ident = json.dumps({'job_id': 'j1', 'pid': os.getpid(), 'process_token': process_token(os.getpid()),
                             'started_at': '2026-11-14T00:00:00+00:00'})
    chat_marker.write_text(f'agy\n2026-11-14T00:00:00+00:00\n{live_ident}\n', encoding='utf-8')
    assert dashboard.running_agents(tmp_path) == ['agy']


@pytest.fixture
def live(tmp_path, monkeypatch):
    """Server with the real actions, a project at the medical gate, and one render file."""
    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    monkeypatch.setattr(factory, 'running_pid', lambda _: 1)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: tmp_path / 'config' / 'approver-pin.json')
    rev = read_yaml(project / 'project.yaml')['active_revision']
    renders = project / 'revisions' / rev / 'renders'
    renders.mkdir(parents=True, exist_ok=True)
    (renders / 'video.mp4').write_bytes(bytes(range(100)))
    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, project
    srv.shutdown()
    srv.server_close()


def post_json(srv, path, payload):
    port = srv.server_address[1]
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request('POST', path, body=json.dumps(payload).encode('utf-8'),
                 headers={'Host': f'127.0.0.1:{port}', 'X-Dashboard-Token': 'tok',
                          'Content-Type': 'application/json'})
    response = conn.getresponse()
    body = json.loads(response.read().decode('utf-8'))
    conn.close()
    return response.status, body


def test_channel_reconcile_not_posted_requires_token_and_confirmation(live):
    srv, project = live
    receipt_id = 'a' * 64
    path = srv.root / 'topics' / 'channel-publications' / f'{receipt_id}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    original = {'receipt_id': receipt_id, 'platform': 'tiktok', 'connection_method': 'browser_session',
                'status': 'needs_reconciliation', 'slug': project.name, 'revision': '001', 'clip_id': 'CL01',
                'sha256': 'b' * 64, 'account': {'id': 'acct'}}
    path.write_text(json.dumps(original), encoding='utf-8')

    endpoint = '/api/channel/publish-reconcile-not-posted'
    payload = {'receipt_id': receipt_id, 'confirmed': True}
    port = srv.server_address[1]
    for auth_headers in ({}, {'X-Dashboard-Token': 'wrong'}):
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            conn.request('POST', endpoint, body=json.dumps(payload),
                         headers={'Host': f'127.0.0.1:{port}', 'Content-Type': 'application/json', **auth_headers})
            response = conn.getresponse()
            assert response.status == 403
            assert json.loads(response.read()) == {'error': 'forbidden'}
        finally:
            conn.close()
    assert post_json(srv, endpoint, {'receipt_id': receipt_id})[0] == 400
    assert json.loads(path.read_text(encoding='utf-8')) == original

    status, response = post_json(srv, endpoint, payload)
    assert status == 200
    assert response['status'] == 'reconciled_not_posted'
    assert response['reconciliation']['decision'] == 'not_posted'
    assert json.loads(path.read_text(encoding='utf-8')) == response['message']


def test_bundle_lists_products_and_media(live):
    srv, project = live
    status, body = request(srv, 'GET', f'/api/project/{project.name}/bundle')
    data = json.loads(body)
    assert status == 200
    assert data['gate'] == 'medical'
    assert data['media'][0]['url'] == f'/media/{project.name}/video.mp4'
    assert request(srv, 'GET', '/api/project/khong-co/bundle')[0] == 404


def test_media_supports_range_and_blocks_traversal(live):
    srv, project = live
    port = srv.server_address[1]
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    conn.request('GET', f'/media/{project.name}/video.mp4',
                 headers={'Host': f'127.0.0.1:{port}', 'Range': 'bytes=10-19'})
    response = conn.getresponse()
    assert response.status == 206
    assert response.getheader('Content-Range') == 'bytes 10-19/100'
    assert response.read() == bytes(range(10, 20))
    conn.close()
    assert request(srv, 'GET', f'/media/{project.name}/video.mp4')[0] == 200
    assert request(srv, 'GET', f'/media/{project.name}/..%2F..%2F..%2Fproject.yaml')[0] == 404
    with pytest.raises(LookupError):
        _, manifest = srv.project_dir(project.name)
        dashboard.media_file(project, manifest, '../../../project.yaml')


def test_comment_drafts_fold_into_reject_and_are_remembered(live, monkeypatch):
    from healthvideo.approver_pin import set_pin
    from healthvideo.workflows import standards

    srv, project = live
    pin = srv.root / 'config' / 'approver-pin.json'
    set_pin('918273', path=pin)
    assert post_json(srv, f'/api/project/{project.name}/comment', {'target': 'L01', 'text': 'Cắt đuôi'})[0] == 200
    assert json.loads(request(srv, 'GET', '/api/status')[1])['projects'][0]['comments'] == 1
    rev = read_yaml(project / 'project.yaml')['active_revision']
    status, body = post_json(srv, f'/api/project/{project.name}/decide',
                             {'action': 'reject', 'revision': rev, 'reviewer': 'Tu', 'pin': '918273', 'resume': 1})
    assert status == 200, body
    assert 'ghi nhớ' in body['message']
    assert read_yaml(project / 'project.yaml')['state'] == 'needs_medical_revision'
    assert dashboard.load_draft(srv.root, project.name) == []
    assert '- L01: Cắt đuôi' in standards.load(srv.root)[-1]['text']


def test_standards_add_and_list(live):
    srv, _ = live
    assert post_json(srv, '/api/standards/add', {'text': ' '})[0] == 400
    assert post_json(srv, '/api/standards/add', {'text': 'Không dồn thẻ nguồn cuối video'})[0] == 200
    entries = json.loads(request(srv, 'GET', '/api/standards')[1])['entries']
    assert entries[0]['text'] == 'Không dồn thẻ nguồn cuối video'
    assert entries[0]['slug'] == 'chung'


def test_shortcut_spec_targets_app_command(tmp_path):
    spec = dashboard.shortcut_spec(tmp_path, tmp_path / 'Desktop')
    assert spec['path'].endswith('Xưởng video.lnk')
    assert ' app --root ' in spec['arguments']
    assert str(tmp_path.resolve()) in spec['arguments']


def test_cli_app_reuses_running_dashboard(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    monkeypatch.setattr(dashboard, 'existing_dashboard', lambda port: True)
    result = CliRunner().invoke(cli.app, ['app', '--root', str(tmp_path), '--no-browser'])
    assert result.exit_code == 0, result.output
    assert 'App đã mở sẵn' in result.output


@pytest.mark.parametrize('path', ['/api/topics/add', '/api/library/select', '/api/library/import',
                                  '/api/project/offline-topic/retry', '/api/project/offline-topic/reopen'])
def test_operations_routes_require_token_and_local_host(server, path):
    srv, _, _ = server
    assert request(srv, 'POST', path)[0] == 403
    assert request(srv, 'POST', path, headers={'Host': 'evil.test', 'X-Dashboard-Token': 'tok'})[0] == 403


def test_topics_and_operations_routes(live):
    srv, project = live
    status, data = post_json(srv, '/api/topics/add', {'slug': 'offline-topic', 'title': 'Offline', 'question': 'Fixture'})
    assert status == 200, data
    assert json.loads(request(srv, 'GET', '/api/topics')[1])['entries'][0]['slug'] == 'offline-topic'
    status, body = request(srv, 'GET', f'/api/project/{project.name}/operations')
    assert status == 200 and json.loads(body)['revision'] == '001'
    assert post_json(srv, f'/api/project/{project.name}/retry', {'expected_revision': '002'})[0] == 400
    assert post_json(srv, f'/api/project/{project.name}/reopen', {'confirmed': False})[0] == 400


def test_library_select_import_preview_and_no_client_paths(live, monkeypatch, tmp_path):
    from PIL import Image

    from healthvideo.workflows import asset_library

    srv, project = live
    source = tmp_path / 'picker.png'
    Image.new('RGB', (32, 24), 'green').save(source)
    monkeypatch.setattr(asset_library, 'choose_image', lambda: source)
    # The browser cannot use either import or the picker to read arbitrary paths.
    for route in ('import', 'select'):
        assert post_json(srv, f'/api/library/{route}', {'slug': project.name, 'source': str(source)})[0] == 400
    status, body = post_json(srv, '/api/library/select', {'slug': project.name, 'expected_revision': '001'})
    assert status == 200, body
    selection = body['message']['selection_id']
    payload = {'slug': project.name, 'expected_revision': '001', 'selection_id': selection,
                   'origin': 'Muse AI', 'prompt': 'Offline fixture green', 'license': 'Fixture permission',
                   'source_url': 'https://example.test/fixture'}
    assert post_json(srv, '/api/library/import', payload)[0] == 200
    assert post_json(srv, '/api/library/import', payload)[0] == 400
    status, data = request(srv, 'GET', '/api/library?kind=imported&query=green')
    assert status == 200
    asset = json.loads(data)['items'][0]
    assert asset['slug'] == project.name
    conn = HTTPConnection('127.0.0.1', srv.server_address[1])
    conn.request('GET', f"/media/{project.name}/library/{asset['id']}")
    response = conn.getresponse()
    assert response.status == 200
    assert response.read().startswith(b'\x89PNG')
    conn.close()
    assert request(srv, 'GET', f'/media/{project.name}/library/..%2F..%2Fpicker.png')[0] == 404


def test_media_rejects_escaped_render_directory(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret.png').write_bytes(b'secret')
    renders = project / 'revisions/001/renders'
    try:
        renders.symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi

        _winapi.CreateJunction(str(outside), str(renders))
    from healthvideo.domain.project_v2 import ProjectManifestV2
    with pytest.raises(LookupError):
        dashboard.media_file(project, ProjectManifestV2.model_validate(read_yaml(project / 'project.yaml')), 'secret.png')


@pytest.mark.parametrize('mode', ['unconfigured', 'missing', 'wrong', 'locked', 'shared_lock', 'valid'])
def test_reopen_pin_and_feedback(server, monkeypatch, mode):
    from datetime import UTC, datetime

    from healthvideo.approver_pin import set_pin
    from healthvideo.domain.gate_review import GateKind
    from healthvideo.workflows import standards
    from healthvideo.workflows.gate_review import approve_gate

    srv, project, _ = server
    monkeypatch.setattr(dashboard, 'reviewer_name', lambda: 'Configured doctor')
    pin_file = srv.root / 'config/approver-pin.json'
    if mode != 'unconfigured':
        set_pin('918273', path=pin_file)
    if mode == 'shared_lock':
        for _ in range(4):
            with pytest.raises(PermissionError):
                dashboard.decide(srv.root, project,
                                 {'revision': '001', 'action': 'approve', 'pin': 'bad'}, limiter=srv.limiter)
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    standards.record(srv.root, slug='prior', gate='medical', revision='001', kind='comment', text='Keep prior')
    prior = standards.load(srv.root)
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob('*') if p.is_file()}
    body = {'expected_revision': '001', 'confirmed': True, 'reviewer': 'Body doctor',
            'reason': 'Replace the fixture image', 'changed': ['storyboard/storyboard.yaml']}
    url = f'/api/project/{project.name}/reopen'
    if mode in {'locked', 'shared_lock'}:
        for _ in range(5 if mode == 'locked' else 1):
            assert post_json(srv, url, {**body, 'pin': 'bad'})[0] == 403
        assert srv.limiter.locked_until > srv.limiter.clock()
    if mode != 'missing':
        body['pin'] = 'bad' if mode == 'wrong' else '918273'
    status, payload = post_json(srv, url, body)
    if mode != 'valid':
        assert status == (400 if mode == 'unconfigured' else 403), payload
        assert {p.relative_to(project): p.read_bytes() for p in project.rglob('*') if p.is_file()} == before
        assert standards.load(srv.root) == prior
    else:
        assert status == 200, payload
        assert read_yaml(project / 'project.yaml')['state'] == 'needs_medical_revision'
        entries = standards.load(srv.root)
        assert entries[:-1] == prior
        assert entries[-1]['text'] == body['reason']
        assert entries[-1]['reviewer'] == 'Configured doctor'
        assert entries[-1]['kind'] == 'reopen'
        assert '918273' not in (srv.root / 'profiles/doctor-feedback.yaml').read_text(encoding='utf-8')


def _with_server(tmp_path, fn):
    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        return fn(srv)
    finally:
        srv.shutdown()
        srv.server_close()


def test_auto_publish_settings_require_dashboard_token_and_reads_are_offline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from healthvideo.workflows import channel_publishing as pub

    fake = SimpleNamespace(connection_status=lambda root: {'youtube': {'account_id': 'channel', 'display_name': 'Doctor channel'}},
        authorized_account=lambda *a, **k: {'account_id': 'channel', 'access_token': 'do-not-expose'})
    monkeypatch.setattr(pub, '_connections', lambda: fake)
    monkeypatch.setattr(pub, '_request', lambda *a, **k: pytest.fail('Network on overview'))
    def check(srv):
        status, raw = request(srv, 'GET', '/api/channel/auto-publish')
        assert status == 200 and json.loads(raw)['settings']['youtube_enabled'] is False
        for token, expected in [(None, 403), ('wrong', 403), ('tok', 200)]:
            conn = HTTPConnection('127.0.0.1', srv.server_address[1], timeout=5)
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['X-Dashboard-Token'] = token
            conn.request('POST', '/api/channel/auto-publish', json.dumps({'youtube_enabled': True, 'youtube_privacy': 'public'}), headers)
            response = conn.getresponse()
            body = response.read().decode()
            assert response.status == expected
            assert 'do-not-expose' not in body
            conn.close()
        assert json.loads(request(srv, 'GET', '/api/overview')[1])['auto_publish']['settings']['account']['id'] == 'channel'
    _with_server(tmp_path, check)


def test_overview_shape(tmp_path):
    from datetime import datetime, timedelta

    from healthvideo.agents import QUOTA_FILE, QuotaBook
    from healthvideo.company import ModelSlot

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    now = datetime.now().astimezone()
    QuotaBook(tmp_path / QUOTA_FILE).rest(
        ModelSlot(cli='codex', model='gpt-6-astra'), now + timedelta(hours=2), 'usage limit'
    )

    def check(srv):
        status, body = request(srv, 'GET', '/api/overview')
        assert status == 200
        data = json.loads(body)
        assert {'tiles', 'decisions', 'projects', 'resting', 'channel'} <= set(data)
        assert set(data['tiles']) == {
            'running', 'waiting_doctor', 'done_7d', 'done_30d',
            'avg_days_topic_to_video', 'models_resting',
        }
        assert data['tiles']['waiting_doctor'] == 1
        assert data['tiles']['models_resting'] == 1
        assert data['channel']['connected'] is False
        assert len(data['decisions']) == 1
        assert {'slug', 'title', 'gate', 'count'} <= set(data['decisions'][0])
        assert data['decisions'][0]['slug'] == project.name
        assert data['decisions'][0]['gate'] == 'medical'
        assert len(data['projects']) == 1
        assert {'slug', 'title', 'stage_index', 'state', 'preview_url', 'status_line'} <= set(data['projects'][0])
        assert len(data['resting']) == 1

    _with_server(tmp_path, check)


def test_activity_drops_job_whose_process_died(tmp_path, monkeypatch):
    from healthvideo.process import process_token
    from healthvideo.workflows.dashboard import activity
    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    live_tok = process_token(os.getpid())
    rows = [
        {'at': '2026-11-13T22:08:56+07:00', 'role': 'coordinator', 'cli': 'agy', 'model': 'm',
         'slug': 'chung', 'step': 'coordinator', 'event': 'start', 'ok': None,
         'pid': 2 ** 30, 'process_token': 'win:dead', 'job_id': 'dead-job'},
        {'at': '2026-11-13T22:09:00+07:00', 'role': 'writer', 'cli': 'agy', 'model': 'm',
         'slug': 'gout', 'step': 'draft', 'event': 'start', 'ok': None,
         'pid': os.getpid(), 'process_token': live_tok, 'job_id': 'live-job'},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
    data = activity(tmp_path)
    assert [item['step'] for item in data['running']] == ['draft']
    assert data['recent'][0]['interrupted'] is True


def test_activity_running_job_listed(tmp_path, monkeypatch):
    from healthvideo.process import process_token

    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    live_tok = process_token(os.getpid())
    rows = [
        {'at': '2026-11-08T10:00:00+07:00', 'role': 'medical_expert', 'cli': 'claude',
         'model': 'claude-opus-5-5', 'slug': 'gout', 'step': 'research', 'event': 'start', 'ok': None},
        {'at': '2026-11-08T10:02:00+07:00', 'role': 'medical_expert', 'cli': 'claude',
         'model': 'claude-opus-5-5', 'slug': 'gout', 'step': 'research', 'event': 'end', 'ok': True},
        {'at': '2026-11-08T10:05:00+07:00', 'role': 'writer', 'cli': 'agy',
         'model': 'claude-opus-5-5-high', 'slug': 'gout', 'step': 'draft', 'event': 'start', 'ok': None,
         'pid': os.getpid(), 'process_token': live_tok, 'job_id': 'job-draft-1'},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    def check(srv):
        status, body = request(srv, 'GET', '/api/activity?limit=10')
        assert status == 200
        data = json.loads(body)
        assert len(data['running']) == 1
        assert data['running'][0]['step'] == 'draft'
        assert data['running'][0]['model'] == 'claude-opus-5-5-high'
        assert data['running'][0]['running'] is True
        assert any(item['step'] == 'research' and item['ok'] is True for item in data['recent'])
        assert any(item['step'] == 'draft' and item['running'] is True for item in data['items'])

    _with_server(tmp_path, check)


def test_timeline_from_render_input(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    rev = project / 'revisions/001'
    renders = rev / 'renders'
    renders.mkdir(parents=True, exist_ok=True)
    (renders / 'render-input.json').write_text(json.dumps({
        'fps': 30,
        'scenes': [
            {'id': 'S01', 'start_frame': 0, 'duration_frames': 90},
            {'id': 'S07', 'start_frame': 90, 'duration_frames': 150},
        ],
    }), encoding='utf-8')
    write_yaml_atomic(rev / 'reviews/changes/20261108-requested.yaml', {
        'at': '2026-11-08T10:00:00+07:00',
        'by': 'doctor-chat',
        'kind': 'edit_production',
        'brief': 'Đổi hình S07 sang dạng kim',
        'context': {'scene': 'S07', 'time_s': 4},
        'applied': False,
    })

    def check(srv):
        status, body = request(srv, 'GET', f'/api/projects/{project.name}/timeline')
        assert status == 200
        data = json.loads(body)
        assert data == [
            {'scene': 'S01', 'start_s': 0.0, 'end_s': 3.0, 'open_change': False},
            {'scene': 'S07', 'start_s': 3.0, 'end_s': 8.0, 'open_change': True},
        ]

    _with_server(tmp_path, check)


def test_timeline_missing_render_is_empty(tmp_path):
    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')

    def check(srv):
        status, body = request(srv, 'GET', f'/api/projects/{project.name}/timeline')
        assert status == 200
        assert json.loads(body) == []

    _with_server(tmp_path, check)


def test_html_has_sections_in_order():
    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    positions = [html.index(f'id="{sec}"') for sec in ('tiles', 'decisions', 'projects', 'activity', 'channel')]
    assert positions == sorted(positions)


def test_feedback_tab_removed():
    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    assert 'data-ops-tab="feedback"' not in html
    assert 'id="ops-feedback"' not in html


def test_general_feedback_routes_to_chat_input():
    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    marker = "$('pv-general').onclick="
    snippet = html.split(marker, 1)[1].splitlines()[0]
    assert "$('chat-input')" in snippet
    assert "$('chat-panel')" in snippet
    assert "$('gen-row')" not in snippet


def test_studio_route_launches_once_and_logs(tmp_path, monkeypatch):
    calls = []
    checks = []

    def ready(url, **kwargs):
        from contextlib import nullcontext
        from types import SimpleNamespace

        checks.append(url)
        if len(checks) == 1:
            raise OSError('Connection refused during startup')
        return nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(dashboard, 'urlopen', ready)

    class FakeProc:
        def poll(self):
            return None

    monkeypatch.setattr(dashboard, 'resolve_pnpm_argv', lambda args: ['pnpm', *args])
    monkeypatch.setattr(
        dashboard.subprocess, 'Popen',
        lambda argv, **kw: calls.append((argv, kw)) or FakeProc(),
    )

    def check(srv):
        status, data = post_json(srv, '/api/studio', {})
        assert status == 200
        assert 'http' in data['url']
        assert calls[0][0] == ['pnpm', '--dir', 'video', 'exec', 'remotion', 'studio']
        assert (tmp_path / 'cache/studio.log').is_file()
        status2, data2 = post_json(srv, '/api/studio', {})
        assert status2 == 200
        assert data2['url'] == data['url']
        assert len(calls) == 1
        assert len(checks) >= 3

    _with_server(tmp_path, check)


def test_progress_counts_tasks_and_lists_work_in_progress(tmp_path):
    assert dashboard.progress(tmp_path)["total"] == 0
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "progress.yaml").write_text(
        "updated: '2026-11-11'\n"
        "phases:\n"
        "- id: P0\n"
        "  title: An toan\n"
        "  tasks:\n"
        "  - {id: '0.1', title: a, status: done, owner: claude}\n"
        "  - {id: '0.2', title: b, status: doing, owner: agy, note: n}\n"
        "  - {id: '0.3', title: c, status: bogus}\n",
        encoding="utf-8",
    )
    result = dashboard.progress(tmp_path)
    assert (result["done"], result["total"], result["updated"]) == (1, 3, "2026-11-11")
    assert [task["id"] for task in result["doing"]] == ["0.2"]
    assert result["phases"][0]["done"] == 1
    assert result["phases"][0]["tasks"][2]["status"] == "todo"


def test_company_route_returns_all_roles_recent_five_and_drops_dead_pid(tmp_path, monkeypatch):
    from healthvideo.process import process_token

    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    live_tok = process_token(os.getpid())
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        # Dead-pid orphaned start for writer on gout at 09:00; 10:05 end is newer & ok=True.
        {'at': '2026-11-12T09:00:00+07:00', 'role': 'writer', 'cli': 'codex',
         'model': 'gpt-6.1-sol', 'slug': 'gout', 'step': 'draft', 'event': 'start',
         'ok': None, 'pid': 2 ** 30, 'process_token': 'win:dead', 'job_id': 'dead-w'},
        {'at': '2026-11-12T10:00:00+07:00', 'role': 'writer', 'cli': 'agy',
         'model': 'gemini-4-carbon-high', 'slug': 'gout', 'step': 'draft', 'event': 'start', 'ok': None},
        {'at': '2026-11-12T10:05:00+07:00', 'role': 'writer', 'cli': 'agy',
         'model': 'gemini-4-carbon-high', 'slug': 'gout', 'step': 'draft', 'event': 'end', 'ok': True},
    ]
    for i in range(6):
        t_start = f'2026-11-12T10:{10 + i * 2:02d}:00+07:00'
        t_end = f'2026-11-12T10:{11 + i * 2:02d}:00+07:00'
        rows.append({'at': t_start, 'role': 'medical_expert', 'cli': 'claude',
                     'model': 'claude-sonnet-5-5', 'slug': f'topic-{i}', 'step': 'research',
                     'event': 'start', 'ok': None})
        rows.append({'at': t_end, 'role': 'medical_expert', 'cli': 'claude',
                     'model': 'claude-sonnet-5-5', 'slug': f'topic-{i}', 'step': 'research',
                     'event': 'end', 'ok': i != 5})
    rows.append({'at': '2026-11-12T11:00:00+07:00', 'role': 'copywriter', 'cli': 'agy',
                 'model': 'gemini-pro-orchestrator', 'slug': 'gout', 'step': 'posts',
                 'event': 'start', 'ok': None, 'pid': os.getpid(),
                 'process_token': live_tok, 'job_id': 'copy-live'})
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    def check(srv):
        status, body = request(srv, 'GET', '/api/company')
        assert status == 200
        data = json.loads(body)
        by_id = {role['id']: role for role in data['roles']}
        expected_roles = {
            'scout', 'medical_expert', 'writer', 'script_critic', 'art_director',
            'editor', 'fixer', 'product_critic', 'copywriter', 'coordinator',
            'coordinator_senior', 'feedback_analyst', 'repair_engineer',
        }
        assert expected_roles <= set(by_id)
        assert len(by_id) == 17
        assert by_id['writer']['running'] == []
        assert by_id['writer']['last_error'] is False
        assert len(by_id['copywriter']['running']) == 1
        assert by_id['copywriter']['running'][0]['step'] == 'posts'
        assert len(by_id['medical_expert']['recent']) == 5
        assert by_id['medical_expert']['recent'][0]['slug'] == 'topic-5'
        assert by_id['medical_expert']['last_error'] is True
        assert by_id['medical_expert']['models_used'] == [
            {'cli': 'claude', 'model': 'claude-sonnet-5-5', 'count': 6}
        ]
        assert by_id['scout']['name']
        assert by_id['scout']['configured_models']
        assert by_id['scout']['recent'] == []
        assert by_id['scout']['models_used'] == []
        assert by_id['scout']['last_error'] is False

    _with_server(tmp_path, check)


def test_company_route_keeps_both_roles_running_on_same_topic(tmp_path, monkeypatch):
    from healthvideo.process import process_token

    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    live_tok = process_token(os.getpid())
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {'at': '2026-11-12T10:00:00+07:00', 'role': 'writer', 'cli': 'agy',
         'model': 'gemini-4-carbon-high', 'slug': 'gout', 'step': 'draft',
         'event': 'start', 'ok': None, 'pid': os.getpid(), 'process_token': live_tok, 'job_id': 'w-1'},
        {'at': '2026-11-12T10:01:00+07:00', 'role': 'copywriter', 'cli': 'agy',
         'model': 'gemini-pro-orchestrator', 'slug': 'gout', 'step': 'posts',
         'event': 'start', 'ok': None, 'pid': os.getpid(), 'process_token': live_tok, 'job_id': 'c-1'},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    def check(srv):
        status, body = request(srv, 'GET', '/api/company')
        assert status == 200
        by_id = {role['id']: role for role in json.loads(body)['roles']}
        assert len(by_id['writer']['running']) == 1
        assert by_id['writer']['running'][0]['running'] is True
        assert by_id['writer']['running'][0]['slug'] == 'gout'
        assert len(by_id['copywriter']['running']) == 1
        assert by_id['copywriter']['running'][0]['running'] is True
        assert by_id['copywriter']['running'][0]['slug'] == 'gout'

    _with_server(tmp_path, check)


def test_stopped_pipeline_stays_idle_while_live_chat_works(tmp_path, monkeypatch):
    from healthvideo.process import process_token
    from healthvideo.storage.files import write_yaml_atomic

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = 'production_in_progress'
    write_yaml_atomic(project / 'project.yaml', manifest)

    live_tok = process_token(os.getpid())
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({
        'at': '2026-11-14T15:00:00+07:00', 'role': 'coordinator', 'cli': 'agy',
        'model': 'gemini-4-hydrogen-medium', 'slug': 'chung', 'step': 'chat',
        'event': 'start', 'ok': None, 'pid': os.getpid(),
        'process_token': live_tok, 'job_id': 'chat-live-1',
    }) + '\n', encoding='utf-8')

    def check(srv):
        ov = json.loads(request(srv, 'GET', '/api/overview')[1])
        assert ov['tiles']['running'] == 0
        comp = json.loads(request(srv, 'GET', '/api/company')[1])
        by_id = {r['id']: r for r in comp['roles']}
        assert by_id['coordinator']['work_state'] == 'working'
        assert 'trả lời chat' in by_id['coordinator']['work_label'].lower()
        assert by_id['writer']['work_state'] == 'idle'
        assert by_id['editor']['work_state'] == 'idle'
        assert comp['production_running'] == []
        assert comp['production']['work_state'] == 'idle'

    _with_server(tmp_path, check)


def test_missing_dead_and_recycled_pid_are_never_busy(tmp_path):
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        # Legacy orphan start missing pid/process_token/job_id
        {'at': '2026-11-14T10:00:00+07:00', 'role': 'scout', 'cli': 'agy',
         'model': 'gemini-4-hydrogen-medium', 'slug': 'q', 'step': 'scout',
         'event': 'start', 'ok': None},
        # Dead PID with token
        {'at': '2026-11-14T10:01:00+07:00', 'role': 'medical_expert', 'cli': 'agy',
         'model': 'gemini-4-carbon-high', 'slug': 'gout', 'step': 'research',
         'event': 'start', 'ok': None, 'pid': 2 ** 30,
         'process_token': 'win:dead', 'job_id': 'dead-1'},
        # Recycled PID: PID is alive (current process) but creation token does not match
        {'at': '2026-11-14T10:02:00+07:00', 'role': 'writer', 'cli': 'codex',
         'model': 'gpt-6.1-sol', 'slug': 'gout', 'step': 'draft',
         'event': 'start', 'ok': None, 'pid': os.getpid(),
         'process_token': 'win:recycled-token', 'job_id': 'recycled-1'},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    act = dashboard.activity(tmp_path)
    assert act['running'] == []
    comp = dashboard.company_roster(tmp_path)
    by_id = {r['id']: r for r in comp['roles']}
    assert by_id['scout']['running'] == []
    assert by_id['scout']['work_state'] in {'idle', 'unknown'}
    assert by_id['medical_expert']['running'] == []
    assert by_id['medical_expert']['work_state'] == 'idle'
    assert by_id['medical_expert']['last_error'] is False
    assert by_id['writer']['running'] == []
    assert by_id['writer']['work_state'] == 'idle'
    assert by_id['writer']['last_error'] is False


def test_same_role_concurrent_jobs_match_by_job_id(tmp_path):
    from healthvideo.process import process_token

    live_tok = process_token(os.getpid())
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {'at': '2026-11-14T12:00:00+07:00', 'role': 'coordinator', 'cli': 'agy',
         'model': 'gemini-4-hydrogen-medium', 'slug': 'chung', 'step': 'chat',
         'event': 'start', 'ok': None, 'pid': os.getpid(),
         'process_token': live_tok, 'job_id': 'job-first'},
        {'at': '2026-11-14T12:00:05+07:00', 'role': 'coordinator', 'cli': 'agy',
         'model': 'gemini-4-hydrogen-medium', 'slug': 'chung', 'step': 'chat',
         'event': 'start', 'ok': None, 'pid': os.getpid(),
         'process_token': live_tok, 'job_id': 'job-second'},
        {'at': '2026-11-14T12:00:12+07:00', 'role': 'coordinator', 'cli': 'agy',
         'model': 'gemini-4-hydrogen-medium', 'slug': 'chung', 'step': 'chat',
         'event': 'end', 'ok': True, 'pid': os.getpid(),
         'process_token': live_tok, 'job_id': 'job-first'},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    act = dashboard.activity(tmp_path)
    assert [r['job_id'] for r in act['running']] == ['job-second']
    assert act['running'][0]['started_at'] == '2026-11-14T12:00:05+07:00'
    assert act['recent'][0]['job_id'] == 'job-first'
    assert act['recent'][0]['duration_s'] == 12.0


def test_production_running_requires_verified_marker_not_project_state(tmp_path, monkeypatch):
    from healthvideo.process import process_token
    from healthvideo.storage.files import write_yaml_atomic

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = 'medically_approved'
    write_yaml_atomic(project / 'project.yaml', manifest)

    # Merely being in medically_approved or production_in_progress is not execution.
    comp = dashboard.company_roster(tmp_path)
    assert comp['production_running'] == []
    assert comp['production']['work_state'] == 'idle'

    marker = tmp_path / 'topics/logs' / project.name / '.production-running'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{corrupt-json', encoding='utf-8')
    comp = dashboard.company_roster(tmp_path)
    assert comp['production_running'] == []
    assert comp['production']['work_state'] == 'unknown'

    marker.write_text(json.dumps({
        'pid': os.getpid(), 'process_token': 'win:recycled', 'started_at': '2026-11-14T08:00:00+00:00',
    }), encoding='utf-8')
    comp = dashboard.company_roster(tmp_path)
    assert comp['production_running'] == []
    assert comp['production']['work_state'] == 'idle'

    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    marker.write_text(json.dumps({
        'pid': os.getpid(), 'process_token': process_token(os.getpid()),
        'started_at': '2026-11-14T08:00:00+00:00',
    }), encoding='utf-8')
    comp = dashboard.company_roster(tmp_path)
    assert len(comp['production_running']) == 1
    assert comp['production_running'][0]['slug'] == project.name
    assert comp['production']['work_state'] == 'working'


def _create_named_v2_project(
    projects_dir,
    slug: str,
    state: str,
    *,
    resume_state: str | None = None,
):
    from healthvideo.storage.files import write_yaml_atomic

    project = create_v2_project_fixture(projects_dir, state='awaiting_medical_review')
    target = projects_dir / slug
    project.rename(target)
    manifest = read_yaml(target / 'project.yaml')
    manifest['slug'] = slug
    manifest['state'] = state
    if state in {'needs_medical_revision', 'needs_production_revision', 'blocked'}:
        manifest['side_state'] = {
            'type': state,
            'resume_state': resume_state or 'draft_ready',
            'reason_code': 'test_side_state',
            'entered_at': '2026-11-14T10:00:00+00:00',
        }
    elif state == 'topic_rejected':
        manifest['side_state'] = {
            'type': state,
            'reason_code': 'test_rejected',
            'entered_at': '2026-11-14T10:00:00+00:00',
        }
    else:
        manifest['side_state'] = None
    write_yaml_atomic(target / 'project.yaml', manifest)
    return target


def test_quota_retry_error_and_malformed_sidecar_states(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from healthvideo.agents import QUOTA_FILE, QuotaBook
    from healthvideo.company import load_company
    from healthvideo.workflows import production_retry

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    fixed_now = datetime(2026, 11, 14, 15, 0, 0, tzinfo=UTC)
    company = load_company()
    # Production Neon roles now share the bulk chain. Keep this retry fixture's
    # quota separate so resting bulk models still tests waiting_retry independently.
    company.roles['medical_expert'].models = company.chain('script_critic')
    monkeypatch.setattr(dashboard, 'load_company', lambda *_: company)
    quota = QuotaBook(tmp_path / QUOTA_FILE)

    # 1. Resting just one model in writer's chain does not mark writer waiting_model.
    _create_named_v2_project(
        tmp_path / 'projects', 'bai-viet', 'needs_medical_revision',
        resume_state='awaiting_medical_review',
    )
    quota.rest(company.chain('writer')[0], fixed_now + timedelta(hours=2), '429')

    # 2. Resting ALL models of bulk chain marks copywriter waiting_model when topic waits,
    #    while scout (no topic waiting) remains idle.
    for slot in company.chain('scout'):
        quota.rest(slot, fixed_now + timedelta(hours=1), 'quota')
    p_posts = _create_named_v2_project(tmp_path / 'projects', 'bai-dang', 'production_in_progress')
    posts_log = tmp_path / 'topics/logs/bai-dang'
    posts_log.mkdir(parents=True, exist_ok=True)
    (posts_log / 'waiting-model.txt').write_text((fixed_now + timedelta(minutes=45)).isoformat(), encoding='utf-8')
    # Remove posts.yaml if present so posts is the pending step on bai-dang.
    posts_yaml = p_posts / 'revisions/001/posts/posts.yaml'
    if posts_yaml.exists():
        posts_yaml.unlink()

    # 3. Valid transient agent-retry.yaml with future retry_after -> waiting_retry.
    research = _create_named_v2_project(tmp_path / 'projects', 'nghien-cuu', 'research_in_progress')
    write_hold_yaml(tmp_path / 'topics/logs/nghien-cuu/agent-retry.yaml', {
        'version': 1,
        'steps': {
            'research': {
                'fingerprint': production_retry.agent_fingerprint(tmp_path, research, 'research', ''),
                'kind': 'transient',
                'attempts': 1,
                'reason': 'TimeoutExpired: network slow',
                'retry_after': (fixed_now + timedelta(minutes=2)).isoformat(),
            },
        },
    })

    # 4. Malformed agent-retry.yaml -> handled safely without faking retry or busy.
    _create_named_v2_project(tmp_path / 'projects', 'cham-bai', 'draft_ready')
    bad_sidecar = tmp_path / 'topics/logs/cham-bai/agent-retry.yaml'
    bad_sidecar.parent.mkdir(parents=True, exist_ok=True)
    bad_sidecar.write_text('version: 1\nsteps: [not-a-dict\n', encoding='utf-8')

    # 5. Blocked project at fixer (revise_production) -> error.
    _create_named_v2_project(
        tmp_path / 'projects', 'sua-hinh', 'needs_production_revision',
        resume_state='production_in_progress',
    )
    ed_log = tmp_path / 'topics/logs/sua-hinh'
    ed_log.mkdir(parents=True, exist_ok=True)
    write_block_fixture(ed_log / 'blocked.txt', 'bước revise_production lỗi: invalid svg\n', encoding='utf-8')

    comp = dashboard.company_roster(tmp_path, now=lambda: fixed_now)
    by_id = {r['id']: r for r in comp['roles']}
    assert by_id['writer']['work_state'] == 'idle'
    assert by_id['scout']['work_state'] == 'idle'
    assert by_id['copywriter']['work_state'] == 'waiting_model'
    assert 'Chờ model' in by_id['copywriter']['work_label']
    assert by_id['medical_expert']['work_state'] == 'waiting_retry'
    assert 'Chờ thử lại' in by_id['medical_expert']['work_label']
    assert by_id['script_critic']['work_state'] in {'unknown', 'error'}
    assert by_id['fixer']['work_state'] == 'error'


def test_html_includes_workshop_3d_and_preserves_section_order():
    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    positions = [
        html.index(f'id="{sec}"')
        for sec in ('tiles', 'decisions', 'projects', 'workshop', 'activity', 'channel')
    ]
    assert positions == sorted(positions)
    assert 'prefers-reduced-motion: reduce' in html
    assert 'id="btn-ws-motion"' in html
    assert 'pyh-ws-motion' in html
    assert 'visibilitychange' in html
    assert 'IntersectionObserver' in html
    assert 'Chưa xác minh' in html
    assert 'Chờ model' in html
    assert 'Chờ thử lại' in html
    assert 'Máy dựng (xưởng tự chạy)' in html
    assert 'medically_approved' in html
    assert 'production_in_progress' in html
    # Render machine working state must come from verified production execution, not project.state.
    assert "p => (p.state === 'medically_approved' || p.state === 'production_in_progress') && !p.blocked" not in html
    for action_cls in (
        'ws-act-researcher', 'ws-act-scout', 'ws-act-medical', 'ws-act-writer',
        'ws-act-storyboard', 'ws-act-voice', 'ws-act-critic',
        'ws-act-art', 'ws-act-editor', 'ws-act-copywriter', 'ws-act-shorts',
        'ws-act-coordinator', 'ws-act-analyst',
    ):
        assert action_cls in html
    assert html.count('https://fonts.googleapis.com') <= 2
    assert 'cdn.' not in html.lower() and 'unpkg' not in html.lower() and 'jsdelivr' not in html.lower()


def test_html_workshop_places_all_16_roles_including_repair_engineer():
    import re

    from healthvideo.company import load_company

    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    counter_match = re.search(r"const WS_COUNTER_BASE = \[([^\]]+)\];", html)
    assert counter_match is not None
    counter_ids = re.findall(r"'([^']+)'", counter_match.group(1))
    assert counter_ids == ['coordinator', 'coordinator_senior', 'feedback_analyst', 'repair_engineer', 'fixer']

    workshop_slice = html[html.index('const WS_LINE_1 ='):html.index('const WS_SHIRTS =')]
    company = load_company()
    assert len(company.roles) == 17
    for role_id in company.roles:
        assert f"'{role_id}'" in workshop_slice, role_id


def test_html_workshop_animations_and_repair_engineer_motion(tmp_path):
    import re
    import shutil
    import subprocess

    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    shirts_block = html[html.index('const WS_SHIRTS ='):html.index('const WS_ROLE_ACT =')]
    role_act_block = html[html.index('const WS_ROLE_ACT ='):html.index('const WS_STATE_META =')]
    assert 'repair_engineer:' in shirts_block
    assert "repair_engineer:'ws-act-repair'" in role_act_block

    for marker in (
        '.ws-act-repair',
        '.ws-mach-gear',
        '.ws-mach-progress',
        '.ws-person-bob',
        '.ws-badge-dot',
        '@keyframes ws-station-glow',
        '@keyframes ws-station-scan',
        '#workshop:not([data-motion="on"])',
    ):
        assert marker in html, marker

    scripts = re.findall(r'<script[^>]*>([\s\S]*?)</script>', html)
    assert scripts
    node = shutil.which('node')
    if node:
        for idx, script in enumerate(scripts):
            js_file = tmp_path / f'dashboard_script_{idx}.js'
            js_file.write_text(script, encoding='utf-8')
            proc = subprocess.run(
                [node, '--check', str(js_file)],
                capture_output=True,
                check=False,
            )
            assert proc.returncode == 0, f'JS syntax error in <script> #{idx}: {proc.stderr.decode("utf-8", "replace")}'


def test_marker_non_string_job_id_is_rejected(tmp_path, monkeypatch):
    from healthvideo.agents import RUNNING_MARKER
    from healthvideo.process import process_token

    monkeypatch.setattr(factory, 'running_pid', lambda _: 42)
    live_tok = process_token(os.getpid())

    _create_named_v2_project(tmp_path / 'projects', 'bool-job', 'evidence_ready')
    _create_named_v2_project(tmp_path / 'projects', 'int-job', 'research_in_progress')

    bool_marker = tmp_path / 'topics/logs/bool-job' / RUNNING_MARKER
    bool_marker.parent.mkdir(parents=True, exist_ok=True)
    bool_meta = json.dumps({
        'pid': os.getpid(), 'process_token': live_tok,
        'job_id': True, 'step': 'draft', 'started_at': '2026-11-14T10:00:00+00:00',
    })
    bool_marker.write_text(f'agy\n2026-11-14T10:00:00+00:00\n{bool_meta}\n', encoding='utf-8')

    int_marker = tmp_path / 'topics/logs/int-job' / RUNNING_MARKER
    int_marker.parent.mkdir(parents=True, exist_ok=True)
    int_meta = json.dumps({
        'pid': os.getpid(), 'process_token': live_tok,
        'job_id': 123, 'step': 'research', 'started_at': '2026-11-14T10:00:00+00:00',
    })
    int_marker.write_text(f'agy\n2026-11-14T10:00:00+00:00\n{int_meta}\n', encoding='utf-8')

    assert dashboard._read_agent_marker(bool_marker)['state'] == 'unverified'
    assert dashboard._read_agent_marker(int_marker)['state'] == 'unverified'
    assert dashboard.activity(tmp_path)['running'] == []

    by_id = {r['id']: r for r in dashboard.company_roster(tmp_path)['roles']}
    assert by_id['writer']['work_state'] == 'unknown'
    assert by_id['medical_expert']['work_state'] == 'unknown'

    valid_meta = json.dumps({
        'pid': os.getpid(), 'process_token': live_tok,
        'job_id': 'real-job-1', 'step': 'draft', 'started_at': '2026-11-14T10:00:00+00:00',
    })
    bool_marker.write_text(f'agy\n2026-11-14T10:00:00+00:00\n{valid_meta}\n', encoding='utf-8')
    assert dashboard._read_agent_marker(bool_marker)['state'] == 'running'


def test_waiting_model_step_precedence_staleness_terminal_and_corrupt(tmp_path, monkeypatch):
    from datetime import UTC, date, datetime, timedelta

    from healthvideo.agents import QUOTA_FILE, RUNNING_MARKER, QuotaBook
    from healthvideo.company import load_company
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue, queue_path
    from healthvideo.workflows import production_retry

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    fixed_now = datetime(2026, 11, 14, 15, 0, 0, tzinfo=UTC)

    # 1. Non-dict YAML in waiting-model-step.yaml does not raise AttributeError.
    _create_named_v2_project(tmp_path / 'projects', 'bad-list-resume', 'draft_ready')
    bad_list_path = tmp_path / 'topics/logs/bad-list-resume/waiting-model-step.yaml'
    bad_list_path.parent.mkdir(parents=True, exist_ok=True)
    bad_list_path.write_text('- not-a-mapping\n', encoding='utf-8')

    # 2. Terminal projects are ignored even when waiting-model-step.yaml / waiting-model.txt exist.
    for idx, t_state in enumerate(('video_approved', 'packaged', 'published_manual', 'topic_rejected')):
        t_slug = f'done-{idx}'
        t_proj = _create_named_v2_project(tmp_path / 'projects', t_slug, t_state)
        production_retry.record_model_resume(tmp_path, t_proj, 'scout', '')
        (tmp_path / 'topics/logs' / t_slug / 'waiting-model.txt').write_text(
            (fixed_now + timedelta(hours=1)).isoformat(), encoding='utf-8',
        )

    # 3. agent-retry.yaml overrides waiting-model-step.yaml, and unverified_scopes uses final role.
    entry_a = QueueEntry(
        slug='prio-case', title='Tieu de', question='Cau hoi?', doctor_note=None, added=date(2026, 11, 10),
    )
    add_to_queue(tmp_path, entry_a)
    brief_a = json.dumps({'title': entry_a.title, 'question': entry_a.question, 'doctor_note': entry_a.doctor_note}, sort_keys=True)
    p_prio = _create_named_v2_project(tmp_path / 'projects', 'prio-case', 'awaiting_medical_review')
    production_retry.record_model_resume(tmp_path, p_prio, 'draft', brief_a)
    write_hold_yaml(tmp_path / 'topics/logs/prio-case/agent-retry.yaml', {
        'version': 1,
        'steps': {
            'research': {
                'fingerprint': production_retry.agent_fingerprint(tmp_path, p_prio, 'research', brief_a),
                'kind': 'transient',
                'attempts': 1,
                'reason': 'Timeout',
                'retry_after': (fixed_now + timedelta(minutes=5)).isoformat(),
            },
        },
    })
    (tmp_path / 'topics/logs/prio-case' / RUNNING_MARKER).write_text('{bad-json', encoding='utf-8')

    # 4. Stale waiting-model-step.yaml after brief change is ignored (not unknown).
    entry_s = QueueEntry(
        slug='stale-brief', title='Tieu de cu', question='Cau hoi?', doctor_note='Ghi chu A', added=date(2026, 11, 10),
    )
    add_to_queue(tmp_path, entry_s)
    brief_s = json.dumps({'title': entry_s.title, 'question': entry_s.question, 'doctor_note': entry_s.doctor_note}, sort_keys=True)
    p_stale = _create_named_v2_project(tmp_path / 'projects', 'stale-brief', 'awaiting_medical_review')
    production_retry.record_model_resume(tmp_path, p_stale, 'draft', brief_s)
    q_data = read_yaml(queue_path(tmp_path))
    for item in q_data['entries']:
        if item['slug'] == 'stale-brief':
            item['doctor_note'] = 'Ghi chu B'
    write_yaml_atomic(queue_path(tmp_path), q_data)

    by_id = {r['id']: r for r in dashboard.company_roster(tmp_path, now=lambda: fixed_now)['roles']}
    assert by_id['script_critic']['work_state'] == 'unknown'
    assert by_id['scout']['work_state'] == 'idle'
    assert by_id['medical_expert']['work_state'] == 'unknown'
    assert 'Marker thiếu định danh' in by_id['medical_expert']['work_detail']
    assert by_id['writer']['work_state'] == 'idle'

    # 5. Valid forced step at gate marks role_pending_work -> waiting_model when writer chain rests.
    entry_g = QueueEntry(
        slug='gate-forced', title='Gate', question='Hoi?', doctor_note=None, added=date(2026, 11, 10),
    )
    add_to_queue(tmp_path, entry_g)
    brief_g = json.dumps({'title': entry_g.title, 'question': entry_g.question, 'doctor_note': entry_g.doctor_note}, sort_keys=True)
    p_gate = _create_named_v2_project(tmp_path / 'projects', 'gate-forced', 'awaiting_medical_review')
    production_retry.record_model_resume(tmp_path, p_gate, 'draft', brief_g)
    quota = QuotaBook(tmp_path / QUOTA_FILE)
    for slot in load_company().chain('writer'):
        quota.rest(slot, fixed_now + timedelta(minutes=30), '429')
    by_id_gate = {r['id']: r for r in dashboard.company_roster(tmp_path, now=lambda: fixed_now)['roles']}
    assert by_id_gate['writer']['work_state'] == 'waiting_model'

    # 6. Corrupt waiting-model-step.yaml at gate (owner_role=None) maps saved_step to role or avoids crash.
    _create_named_v2_project(tmp_path / 'projects', 'corrupt-raw', 'awaiting_medical_review')
    raw_bad = tmp_path / 'topics/logs/corrupt-raw/waiting-model-step.yaml'
    raw_bad.parent.mkdir(parents=True, exist_ok=True)
    raw_bad.write_text('not: [valid\n', encoding='utf-8')
    dashboard.company_roster(tmp_path, now=lambda: fixed_now)

    _create_named_v2_project(tmp_path / 'projects', 'corrupt-step', 'awaiting_video_review')
    write_hold_yaml(
        tmp_path / 'topics/logs/corrupt-step/waiting-model-step.yaml',
        {'version': 2, 'step': 'posts', 'fingerprint': 'abc'},
    )
    by_id_corrupt = {r['id']: r for r in dashboard.company_roster(tmp_path, now=lambda: fixed_now)['roles']}
    assert by_id_corrupt['copywriter']['work_state'] == 'unknown'


def test_extreme_boundary_timestamps_do_not_crash_on_windows(tmp_path, monkeypatch):
    from datetime import UTC, date, datetime

    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows import production_retry

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    min_now = datetime(1, 1, 1, 0, 0, 0, tzinfo=UTC)
    max_now = datetime(9999, 12, 31, 23, 59, 0, tzinfo=UTC)
    max_iso = '9999-12-31T23:59:59+00:00'
    min_iso = '0001-01-01T00:00:00+00:00'

    add_to_queue(
        tmp_path,
        QueueEntry(slug='min-done', title='Min', question='Q?', doctor_note=None, added=date(1, 1, 1)),
    )
    p_done = _create_named_v2_project(tmp_path / 'projects', 'min-done', 'video_approved')
    write_yaml_atomic(p_done / 'revisions/001/reviews/video-approval.yaml', {'reviewed_at': min_iso})

    _create_named_v2_project(tmp_path / 'projects', 'max-retry', 'production_in_progress')
    max_log = tmp_path / 'topics/logs/max-retry'
    max_log.mkdir(parents=True, exist_ok=True)
    (max_log / 'waiting-model.txt').write_text(max_iso, encoding='utf-8')
    posts_yaml = tmp_path / 'projects/max-retry/revisions/001/posts/posts.yaml'
    if posts_yaml.exists():
        posts_yaml.unlink()

    p_agent = _create_named_v2_project(tmp_path / 'projects', 'max-agent', 'research_in_progress')
    write_hold_yaml(tmp_path / 'topics/logs/max-agent/agent-retry.yaml', {
        'version': 1,
        'steps': {
            'research': {
                'fingerprint': production_retry.agent_fingerprint(tmp_path, p_agent, 'research', ''),
                'kind': 'transient',
                'attempts': 1,
                'reason': 'Max deadline',
                'retry_after': max_iso,
            },
        },
    })

    p_prod = _create_named_v2_project(tmp_path / 'projects', 'max-prod', 'medically_approved')
    (p_prod / 'revisions/001/posts').mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(p_prod / 'revisions/001/posts/posts.yaml', {'title': 'ok'})
    prod_fp = production_retry.production_fingerprint(tmp_path, p_prod, WorkflowState.MEDICALLY_APPROVED)
    write_hold_yaml(tmp_path / 'topics/logs/max-prod/production-retry.yaml', {
        'fingerprint': prod_fp,
        'kind': 'transient',
        'attempts': 1,
        'reason': 'Render backoff',
        'retry_after': max_iso,
    })

    comp = dashboard.company_roster(tmp_path, now=lambda: min_now)
    by_id = {r['id']: r for r in comp['roles']}
    assert by_id['copywriter']['work_state'] == 'waiting_model'
    assert by_id['medical_expert']['work_state'] == 'waiting_retry'
    assert comp['production']['work_state'] == 'waiting_retry'

    ov_min = dashboard.overview(tmp_path, now=lambda: min_now)
    ov_max = dashboard.overview(tmp_path, now=lambda: max_now)
    snap = dashboard.snapshot(tmp_path)
    assert len(ov_min['projects']) == 4
    assert len(ov_max['projects']) == 4
    assert len(snap['projects']) == 4


def test_historical_activity_error_keeps_last_error_without_error_work_state(tmp_path, monkeypatch):
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    log = tmp_path / 'topics/logs/activity.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {'at': '2026-11-12T10:00:00+07:00', 'role': 'medical_expert', 'cli': 'claude',
         'model': 'claude-sonnet-5-5', 'slug': 'deleted-topic', 'step': 'research',
         'event': 'start', 'ok': None},
        {'at': '2026-11-12T10:01:00+07:00', 'role': 'medical_expert', 'cli': 'claude',
         'model': 'claude-sonnet-5-5', 'slug': 'deleted-topic', 'step': 'research',
         'event': 'end', 'ok': False},
    ]
    log.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    by_id = {r['id']: r for r in dashboard.company_roster(tmp_path)['roles']}
    assert by_id['medical_expert']['last_error'] is True
    assert by_id['medical_expert']['work_state'] == 'idle'


def test_corrupt_quota_and_approval_files_keep_overview_and_status_200(tmp_path, monkeypatch):
    from healthvideo.agents import QUOTA_FILE

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    quota_path = tmp_path / QUOTA_FILE
    quota_path.parent.mkdir(parents=True, exist_ok=True)
    quota_path.write_text('models: [broken\n', encoding='utf-8')

    proj = _create_named_v2_project(tmp_path / 'projects', 'bad-approval', 'video_approved')
    approval = proj / 'revisions/001/reviews/video-approval.yaml'
    approval.parent.mkdir(parents=True, exist_ok=True)
    approval.write_text('- not-a-dict\n', encoding='utf-8')

    def check(srv):
        status_ov, body_ov = request(srv, 'GET', '/api/overview')
        assert status_ov == 200
        ov = json.loads(body_ov)
        assert ov['resting'] == []
        assert ov['tiles']['models_resting'] == 0
        assert len(ov['projects']) == 1

        status_st, body_st = request(srv, 'GET', '/api/status')
        assert status_st == 200
        assert len(json.loads(body_st)['projects']) == 1

    _with_server(tmp_path, check)


def test_company_20_routes_research_channel_and_cancel_job(tmp_path, monkeypatch):
    import subprocess
    import sys

    from healthvideo.process import process_token
    from healthvideo.storage.queue import load_queue
    from healthvideo.workflows import researcher

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)

    class _FakeResp:
        def __init__(self, payload: bytes):
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(req, timeout=20.0):
        url = getattr(req, 'full_url', str(req))
        if 'gid=728612942' in url:
            csv_text = (
                'phát_ngôn,hook_trung_lập,câu_hỏi_kiểm_chứng,PMID_DOI,phán_quyết_sơ_bộ,điểm_cần_bác_sĩ_duyệt\n'
                '"Uống nước chanh sáng chữa bách bệnh","Nước chanh buổi sáng có thật sự giải độc?","Uống nước chanh buổi sáng có tác dụng gì và rủi ro men răng ra sao?","PMID:31234567","Cần phân tách rõ lợi ích bù nước và hại men răng","Kiểm tra chống chỉ định dạ dày"\n'
            )
            return _FakeResp(csv_text.encode('utf-8'))
        return _FakeResp('tiêu_đề_Việt\n'.encode())

    monkeypatch.setattr(researcher, 'urlopen', fake_urlopen)

    proc = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(30)'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        token = process_token(proc.pid)
        assert token
        job_dir = tmp_path / 'topics/logs/test-hung-slug'
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / '.job-job123.json').write_text(
            json.dumps({
                'job_id': 'job123',
                'slug': 'test-hung-slug',
                'role': 'writer',
                'step': 'draft',
                'child_pid': proc.pid,
                'child_process_token': token,
            }),
            encoding='utf-8',
        )

        def check(srv):
            st_sync, sync_data = post_json(srv, '/api/research/sync-sheet', {})
            assert st_sync == 200
            assert sync_data['synced_count'] == 1
            assert sync_data['total'] == 1

            st_inbox, raw_inbox = request(srv, 'GET', '/api/research/inbox')
            assert st_inbox == 200
            inbox_data = json.loads(raw_inbox)
            assert inbox_data['summary']['total'] == 1
            topic_slug = inbox_data['items'][0]['slug']

            st_prom, prom_data = post_json(
                srv, '/api/research/promote', {'slug': topic_slug, 'doctor_note': 'Ưu tiên'}
            )
            assert st_prom == 200
            assert prom_data['dossier']['status'] == 'selected'
            assert any(e.slug == topic_slug for e in load_queue(tmp_path))

            st_ch0, raw_ch0 = request(srv, 'GET', '/api/channel')
            assert st_ch0 == 200
            assert json.loads(raw_ch0)['videos_count'] == 0

            st_up, up_data = post_json(
                srv,
                '/api/channel/upsert',
                {
                    'slug': topic_slug,
                    'platform': 'youtube',
                    'title_used': 'Nước chanh buổi sáng dưới góc nhìn y khoa',
                    'views': 12500,
                    'ctr_pct': 6.4,
                    'retention_30s_pct': 71.0,
                    'shares_saves': 320,
                    'top_comments': 'Đau dạ dày uống được không?',
                },
            )
            assert st_up == 200
            assert up_data['total_videos'] == 1

            csv_payload = (
                'Video title,Views,Impressions click-through rate (%),Average percentage viewed (%),platform\n'
                'Ngủ đủ giấc phòng tim mạch,8400,5.2,62.5,youtube\n'
            )
            st_imp, imp_data = post_json(
                srv, '/api/channel/import-csv', {'csv_text': csv_payload, 'platform': 'youtube'}
            )
            assert st_imp == 200
            assert imp_data['imported_count'] == 1
            assert imp_data['total_videos'] == 2

            st_ch1, raw_ch1 = request(srv, 'GET', '/api/channel')
            assert st_ch1 == 200
            assert json.loads(raw_ch1)['videos_count'] == 2

            st_cancel, cancel_data = post_json(srv, '/api/jobs/cancel', {'job_id': 'job123'})
            assert st_cancel == 200
            assert len(cancel_data['cancelled']) == 1
            assert cancel_data['cancelled'][0]['job_id'] == 'job123'
            assert cancel_data['cancelled'][0]['terminated'] is True
            assert not (job_dir / '.job-job123.json').exists()

        _with_server(tmp_path, check)
        proc.wait(timeout=5)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_review_bundle_and_overview_include_rich_inspector_fields(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic

    project = _create_named_v2_project(tmp_path / 'projects', 'rich-topic', 'awaiting_video_review')
    rev = project / 'revisions/001'
    (rev / 'evidence/expert-brief.md').write_text('# Tom tat chuyen gia\nKhong dung thuoc tuy tien.', encoding='utf-8')
    write_yaml_atomic(rev / 'evidence/question.yaml', {
        'patient_population': 'Nguoi truong thanh',
        'intervention': 'Thuoc bo gan',
        'comparison': 'Khong dung',
        'outcome': 'An toan gan',
    })
    write_yaml_atomic(rev / 'script/voice-prep.yaml', {
        'pronunciations': [{'written': 'AST', 'spoken': 'a-es-te', 'note': 'Doc cham'}],
    })
    write_yaml_atomic(rev / 'posts/posts.yaml', {
        'youtube_titles': ['Tieu de thu nghiem'],
        'youtube_description': 'Mo ta ngan',
        'youtube_tags': ['gan', 'suc khoe'],
    })
    write_yaml_atomic(rev / 'posts/shorts-plan.yaml', {
        'clips': [{'id': 'clip-1', 'title': 'Hook ngan', 'start_scene_id': 's1', 'end_scene_id': 's2', 'target_seconds': 45}],
    })
    (rev / 'reviews/pronunciation-qa.json').write_text(json.dumps({
        'status': 'flagged',
        'blocked': True,
        'note': 'Can nghe lai',
        'model_id': 'whisper-test',
        'lines': [{'id': 'L01'}],
        'flags': [{'line': 'L01', 'script_word': 'ALT', 'heard': 'an-te'}],
    }), encoding='utf-8')
    logs_dir = tmp_path / 'topics' / 'logs' / 'rich-topic'
    logs_dir.mkdir(parents=True, exist_ok=True)
    write_yaml_atomic(logs_dir / 'paused.yaml', {'reason': 'Tam dung kiem tra'})
    (logs_dir / 'writer.log').write_text('dong 1\ndong 2\n', encoding='utf-8')

    def check(srv):
        st_ov, raw_ov = request(srv, 'GET', '/api/overview')
        assert st_ov == 200
        ov = json.loads(raw_ov)
        card = next(p for p in ov['projects'] if p['slug'] == 'rich-topic')
        assert card['paused'] is True
        assert card['counts']['has_brief'] is True
        assert card['counts']['has_posts'] is True
        assert card['counts']['claims'] >= 1

        st_b, raw_b = request(srv, 'GET', '/api/project/rich-topic/bundle')
        assert st_b == 200
        bundle = json.loads(raw_b)
        assert bundle['paused'] is True
        assert 'Tom tat chuyen gia' in bundle['expert_brief_md']
        assert bundle['research_meta']['question']['intervention'] == 'Thuoc bo gan'
        assert bundle['voice_prep']['pronunciations'][0]['written'] == 'AST'
        assert bundle['posts']['youtube_titles'] == ['Tieu de thu nghiem']
        assert bundle['shorts_plan']['clips'][0]['id'] == 'clip-1'
        assert bundle['qa_detail']['pronunciation_qa']['blocked'] is True
        assert bundle['qa_detail']['pronunciation_qa']['flagged'][0]['script_word'] == 'ALT'
        assert len(bundle['cli_logs']) == 1
        assert 'dong 2' in bundle['cli_logs'][0]['tail']

    _with_server(tmp_path, check)


@pytest.mark.usefixtures("fake_factory_wake")
def test_project_pause_resume_delete_and_restore_http_lifecycle(tmp_path):
    from datetime import date

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue, load_queue

    add_to_queue(tmp_path, QueueEntry(
        slug='dup-topic',
        title='Chu de trung lap',
        question='Cau hoi thu nghiem trung lap?',
        added=date(2026, 11, 15),
    ))
    project = _create_named_v2_project(tmp_path / 'projects', 'dup-topic', 'draft_ready')

    def check(srv):
        assert request(srv, 'POST', '/api/project/dup-topic/pause')[0] == 403
        assert request(srv, 'POST', '/api/project/dup-topic/delete')[0] == 403
        assert post_json(srv, '/api/project/khong-ton-tai/pause', {})[0] == 404
        assert post_json(srv, '/api/project/khong-ton-tai/delete', {'confirmed': True})[0] == 404
        assert post_json(srv, '/api/project/dup-topic/delete', {'confirmed': False})[0] == 400

        st_pause, res_pause = post_json(srv, '/api/project/dup-topic/pause', {'reason': 'Cho kiem tra'})
        assert st_pause == 200
        assert res_pause['paused'] is True
        paused_file = tmp_path / 'topics/logs/dup-topic/paused.yaml'
        assert paused_file.is_file()

        st_resume, res_resume = post_json(srv, '/api/project/dup-topic/resume', {})
        assert st_resume == 200
        assert res_resume['paused'] is False
        assert not paused_file.exists()

        st_del, res_del = post_json(srv, '/api/project/dup-topic/delete', {
            'confirmed': True,
            'reason': 'Trung chu de',
        })
        assert st_del == 200
        assert res_del['deleted'] is True
        assert res_del['removed_from_queue'] is True
        assert not project.exists()
        assert load_queue(tmp_path) == []

        st_list, raw_list = request(srv, 'GET', '/api/projects/deleted')
        assert st_list == 200
        deleted_items = json.loads(raw_list)['items']
        assert len(deleted_items) == 1
        assert deleted_items[0]['id'] == res_del['archive_id']
        assert deleted_items[0]['slug'] == 'dup-topic'

        st_rest, res_rest = post_json(srv, '/api/projects/restore', {'id': res_del['archive_id']})
        assert st_rest == 200
        assert res_rest['paused'] is True
        assert res_rest['queue_added'] is True
        assert project.is_dir()
        assert paused_file.is_file()
        assert [e.slug for e in load_queue(tmp_path)] == ['dup-topic']

    _with_server(tmp_path, check)


def test_dashboard_html_contains_lifecycle_and_seven_tabs(server):
    srv, _, _ = server
    status, body = request(srv, 'GET', '/')
    assert status == 200
    lowered = body.lower()
    for bad in ('cdn.', 'unpkg', 'jsdelivr'):
        assert bad not in lowered
    for marker in (
        'id="del-dlg"',
        'id="ops-deleted-list"',
        'id="pv-pause"',
        'id="pv-retry"',
        'id="pv-folder"',
        'id="pv-delete"',
        'Tổng quan',
        'Nguồn',
        'Kịch bản',
        'Storyboard',
        'Video',
        'Bài đăng',
        'Nhật ký',
    ):
        assert marker in body

def _handler_of(tmp_path, monkeypatch, state, *, jobs=(), repair=None, blocked=None, paused=False):
    from healthvideo.storage.files import write_yaml_atomic

    project = create_v2_project_fixture(tmp_path / 'projects', state=state)
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True, exist_ok=True)
    if repair is not None:
        write_hold_yaml(logs / 'leader-repair.yaml', repair)
    if blocked is not None:
        write_block_fixture(logs / 'blocked.txt', blocked, encoding='utf-8')
    if paused:
        write_yaml_atomic(logs / 'paused.yaml', {'reason': 'Bác sĩ muốn xem lại'})
    live = [dict(job, slug=project.name) for job in jobs]
    monkeypatch.setattr(dashboard, '_active_running_jobs', lambda root: live)
    snap = next(p for p in dashboard.snapshot(tmp_path)['projects'] if p['slug'] == project.name)
    card = next(p for p in dashboard.overview(tmp_path)['projects'] if p['slug'] == project.name)
    assert snap['handler'] == card['handler']
    assert set(card['handler']) == {'label', 'kind', 'reason'}
    return card['handler']


def test_handler_running_job_is_agent(tmp_path, monkeypatch):
    handler = _handler_of(tmp_path, monkeypatch, 'draft_ready', jobs=[
        {'role': 'writer', 'step': 'revise_medical', 'step_label': 'Đang sửa theo góp ý y khoa'},
    ])
    assert handler['kind'] == 'agent'
    assert handler['label'].endswith('đang sửa theo góp ý y khoa')
    assert handler['label'].split(' đang')[0] == dashboard._role_names()['writer']


def test_handler_leader_repair_needs_attention_is_repair_with_reason(tmp_path, monkeypatch):
    handler = _handler_of(
        tmp_path, monkeypatch, 'draft_ready',
        blocked='Bước draft lỗi: schema sai\nlog_path: x.log',
        repair={'phase': 'needs_attention', 'attempts': 2,
                'incident': {'state': 'draft_ready', 'reason': 'Thiếu claim E06 trong ledger\nchi tiết khác'}},
    )
    assert handler['kind'] == 'repair'
    assert handler['reason'] == 'Thiếu claim E06 trong ledger'
    assert 'Leader' in handler['label']


def test_handler_leader_repair_diagnosing_names_leader(tmp_path, monkeypatch):
    handler = _handler_of(
        tmp_path, monkeypatch, 'draft_ready', blocked='Bước draft lỗi',
        repair={'phase': 'diagnosing', 'incident': {'state': 'draft_ready', 'reason': 'Lỗi tạm thời'}},
    )
    assert handler == {'label': 'Leader đang điều phối sửa lỗi', 'kind': 'repair', 'reason': 'Lỗi tạm thời'}


def test_handler_awaiting_medical_review_is_doctor(tmp_path, monkeypatch):
    handler = _handler_of(tmp_path, monkeypatch, 'awaiting_medical_review')
    assert handler['kind'] == 'doctor'
    assert handler['label'] == 'Chờ bác sĩ'


def test_handler_paused_is_paused(tmp_path, monkeypatch):
    handler = _handler_of(tmp_path, monkeypatch, 'draft_ready', paused=True)
    assert handler == {'label': 'Tạm dừng', 'kind': 'paused', 'reason': 'Bác sĩ muốn xem lại'}


def test_handler_blocked_without_repair_and_idle(tmp_path, monkeypatch):
    blocked = _handler_of(tmp_path, monkeypatch, 'draft_ready', blocked='Bước posts lỗi: thiếu file')
    assert blocked['kind'] == 'blocked'
    assert blocked['reason'] == 'Bước posts lỗi: thiếu file'
    idle = _handler_of(tmp_path / 'idle', monkeypatch, 'draft_ready')
    assert idle['kind'] == 'idle'


def _guidance_note(stuck='Độ chính xác y khoa 5, Hook 6'):
    from healthvideo.workflows import script_review

    return (f'{script_review.CYCLE_LIMIT_REASON} (9 vòng); tiêu chí kẹt: {stuck}. '
            'Bác sĩ gửi hướng dẫn cho Biên kịch qua chat để mở chu kỳ mới.')


def test_script_guidance_item_in_overview_and_doctor_handler(tmp_path, monkeypatch):
    handler = _handler_of(tmp_path, monkeypatch, 'draft_ready', blocked=_guidance_note())
    assert handler == {'label': 'Chờ bác sĩ hướng dẫn Biên kịch', 'kind': 'doctor',
                       'reason': 'Độ chính xác y khoa 5, Hook 6'}
    items = [d for d in dashboard.overview(tmp_path)['decisions'] if d.get('kind') == 'script_guidance']
    assert len(items) == 1
    item = items[0]
    assert item['stuck'] == 'Độ chính xác y khoa 5, Hook 6'
    assert item['rounds'] == 9
    assert 'Trạm 07 chưa đạt sau 3 chu kỳ' in item['message']
    assert {'slug', 'code', 'title'} <= set(item)


def test_script_guidance_ignores_other_blocked_reasons(tmp_path, monkeypatch):
    handler = _handler_of(tmp_path, monkeypatch, 'draft_ready', blocked='Bước posts lỗi: thiếu file')
    assert handler['kind'] == 'blocked'
    assert not any(d.get('kind') == 'script_guidance' for d in dashboard.overview(tmp_path)['decisions'])


def test_video_gate_card_surfaces_station_12_pyh_style_score(tmp_path, monkeypatch):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import product_review as pr

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    manifest = read_yaml(project / 'project.yaml')
    manifest['state'] = 'awaiting_video_review'
    write_yaml_atomic(project / 'project.yaml', manifest)
    rev = project / 'revisions/001'
    write_yaml_atomic(rev / pr.LOG, {
        'version': 1,
        'submitted': 1,
        'rounds': [{
            'round': 1,
            'render_sha256': 'a' * 64,
            'passed': True,
            'scores': {**dict.fromkeys(pr.LEGACY_CRITERIA, 8), pr.STYLE_CRITERION: 9},
            'summary': 'Đạt chuẩn phong cách PYH.',
            'issues': [],
            'checked': ['Đã kiểm contact sheet và hook-transitions'],
            'decisions': [],
        }],
    })
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: tmp_path / 'config' / 'approver-pin.json')
    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=lambda: ['codex'], actions={})
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        status, ov_body = request(srv, 'GET', '/api/overview')
        assert status == 200
        ov = json.loads(ov_body)
        dec = next(d for d in ov['decisions'] if d['slug'] == project.name)
        assert dec['gate'] == 'video'
        assert dec['style_score']['score'] == 9
        assert dec['style_score']['passed'] is True

        status, card_body = request(srv, 'GET', f'/api/project/{project.name}/card')
        assert status == 200
        card = json.loads(card_body)
        assert card['style_score']['score'] == 9

        status, bundle_body = request(srv, 'GET', f'/api/project/{project.name}/bundle')
        assert status == 200
        bundle = json.loads(bundle_body)
        assert bundle['card']['style_score']['score'] == 9
        assert bundle['product_review']['style_score']['score'] == 9

        status, html = request(srv, 'GET', '/')
        assert status == 200
        assert 'Điểm phong cách PYH (Trạm 12)' in html
        assert 'Phong cách PYH:' in html
    finally:
        srv.shutdown()
        srv.server_close()


def test_medanim_dashboard_api_preview_and_pin_approve_reject(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from healthvideo.approver_pin import set_pin
    from healthvideo.storage.files import sha256_file, write_yaml_atomic
    from healthvideo.workflows import medanim_library

    entry_dir = tmp_path / 'library' / 'medanim' / 'alveolar-gas-exchange'
    (entry_dir / 'assets').mkdir(parents=True, exist_ok=True)
    (entry_dir / 'previews').mkdir(parents=True, exist_ok=True)
    svg_path = entry_dir / 'assets' / 'alveolus.svg'
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>\n')
    png_bytes = b'\x89PNG\r\n\x1a\npreview'
    (entry_dir / 'previews' / 'b1.png').write_bytes(png_bytes)

    write_yaml_atomic(entry_dir / 'animation.yaml', {
        'schema_version': '1.0',
        'id': 'alveolar-gas-exchange',
        'title': 'Trao đổi khí tại phế nang',
        'category': 'physiology',
        'summary': 'Khuếch tán O2 và CO2 qua màng phế nang - mao mạch.',
        'target_duration_seconds': 45,
        'compositions': {'landscape': 'MedAnimAlveolarGasExchange', 'portrait': None},
        'sources': [{
            'id': 'wagner2015',
            'pmid': '25595605',
            'pmcid': 'PMC4318661',
            'doi': '10.1183/09031936.00039214',
            'citation': 'Wagner PD. Eur Respir J. 2015.',
            'checked_in': 'full_text',
        }],
        'steps': [{
            'id': 'B1',
            'narration': 'Oxy đi qua màng phế nang - mao mạch.',
            'visual': 'Phế nang và mao mạch phổi.',
            'claim': 'Khuếch tán thụ động qua màng mỏng.',
            'quotes': [{
                'source_id': 'wagner2015',
                'quote': 'Oxygen diffuses across the alveolar capillary membrane into pulmonary capillary blood.',
                'locator': 'Introduction',
            }],
        }],
        'assets': [{
            'file': 'alveolus.svg',
            'source_page': 'https://bioart.niaid.nih.gov/bioart/1',
            'original_url': 'https://bioart.niaid.nih.gov/api/bioarts/1/files/1',
            'author': 'NIAID BioArt',
            'license': 'Public Domain',
            'sha256': sha256_file(svg_path),
        }],
        'medical_audit': {
            'checked_claims': True,
            'checked_anatomy': True,
            'auditor_role': 'medical_expert',
            'audited_at': datetime(2026, 11, 19, 12, 0, tzinfo=UTC).isoformat(),
            'passed': True,
        },
        'open_issues': [],
        'preview_frames': ['previews/b1.png'],
    })

    pin_file = tmp_path / 'config' / 'approver-pin.json'
    set_pin('918273', path=pin_file)
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: pin_file)
    monkeypatch.setattr(medanim_library, 'pin_path', lambda: pin_file)

    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list, actions={})
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # HTML keeps R3.3b markers + adds MedAnim tab
        st_html, html = request(srv, 'GET', '/')
        assert st_html == 200
        assert 'Thư viện hoạt cảnh' in html
        assert 'id="medanim"' in html
        assert '/api/medanim' in html
        assert 'Điểm phong cách PYH (Trạm 12)' in html

        # GET /api/medanim lists pending entry
        st_list, raw_list = request(srv, 'GET', '/api/medanim')
        assert st_list == 200
        catalog = json.loads(raw_list)
        assert catalog['total'] == 1
        assert catalog['pending_count'] == 1
        assert catalog['items'][0]['status'] == 'pending'

        # GET /api/medanim/<id>/preview/<name> serves image & blocks traversal
        port = srv.server_address[1]
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('GET', '/api/medanim/alveolar-gas-exchange/preview/b1.png',
                     headers={'Host': f'127.0.0.1:{port}'})
        resp = conn.getresponse()
        body_bytes = resp.read()
        conn.close()
        assert resp.status == 200
        assert body_bytes == png_bytes
        assert request(srv, 'GET', '/api/medanim/alveolar-gas-exchange/preview/..%2Fanimation.yaml')[0] == 404

        # POST /api/medanim/<id>/approve requires token and valid PIN
        assert request(srv, 'POST', '/api/medanim/alveolar-gas-exchange/approve')[0] == 403
        st_bad, _ = post_json(srv, '/api/medanim/alveolar-gas-exchange/approve',
                              {'pin': '000000', 'reviewer': 'BS An'})
        assert st_bad == 403
        assert not (entry_dir / 'doctor-approval.yaml').exists()

        st_ok, res_ok = post_json(srv, '/api/medanim/alveolar-gas-exchange/approve',
                                 {'pin': '918273', 'reviewer': 'BS An', 'note': 'Đạt'})
        assert st_ok == 200, res_ok
        assert res_ok['approval']['anim_id'] == 'alveolar-gas-exchange'
        assert (entry_dir / 'doctor-approval.yaml').is_file()

        after_approve = json.loads(request(srv, 'GET', '/api/medanim')[1])
        assert after_approve['approved_count'] == 1
        assert after_approve['items'][0]['status'] == 'approved'

        # Editing animation.yaml flips status to needs_reapproval automatically
        anim_yaml = read_yaml(entry_dir / 'animation.yaml')
        anim_yaml['summary'] = 'Cập nhật nội dung sau duyệt.'
        write_yaml_atomic(entry_dir / 'animation.yaml', anim_yaml)
        after_edit = json.loads(request(srv, 'GET', '/api/medanim')[1])
        assert after_edit['needs_reapproval_count'] == 1
        assert after_edit['items'][0]['status'] == 'needs_reapproval'

        # POST /api/medanim/<id>/reject requires reason + PIN
        st_rej_no_reason, _ = post_json(srv, '/api/medanim/alveolar-gas-exchange/reject',
                                        {'pin': '918273', 'reviewer': 'BS An', 'reason': ' '})
        assert st_rej_no_reason == 400
        st_rej, res_rej = post_json(srv, '/api/medanim/alveolar-gas-exchange/reject',
                                    {'pin': '918273', 'reviewer': 'BS An', 'reason': 'Sửa lại bước B1'})
        assert st_rej == 200, res_rej
        assert res_rej['rejection']['reason'] == 'Sửa lại bước B1'
        after_reject = json.loads(request(srv, 'GET', '/api/medanim')[1])
        assert after_reject['items'][0]['status'] == 'rejected'
    finally:
        srv.shutdown()
        srv.server_close()


def test_review_bundle_frame_inspector_and_storyboard_fallback(tmp_path):
    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import product_review as pr

    project = _create_named_v2_project(tmp_path / 'projects', 'nle-video', 'awaiting_video_review')
    rev = project / 'revisions/001'
    renders = rev / 'renders'
    renders.mkdir(parents=True, exist_ok=True)
    (renders / 'video.mp4').write_bytes(b'fake-mp4')

    (renders / 'render-input.json').write_text(json.dumps({
        'fps': 30,
        'format_profile': 'youtube_long',
        'scenes': [
            {
                'id': 'S01',
                'start_frame': 0,
                'duration_frames': 90,
                'visual': 'anatomy_animation',
                'script_line_id': 'L01',
                'claim_id': 'C01',
                'chapter_id': 'CH01',
                'source_marker': '[1]',
                'on_screen_text': 'Ăn mặn tăng huyết áp',
                'narration': 'Ăn mặn có thể làm huyết áp tăng.',
                'mascot_pose': 'explain',
                'anatomy': {'subject': 'liver_organ', 'state': 'normal', 'severity': 0.0, 'motion': 'Giữ khung'},
                'motion': {'emphasis': 'marker-underline-title'},
                'beats': [{'at': 'huyết áp', 'start_frame': 45, 'focus': 'overview', 'labels': ['bp'], 'action': None}],
                'entrances': [{'text': 'Ăn mặn', 'start_frame': 10}],
                'words': [
                    {'text': 'Ăn', 'start_frame': 0, 'end_frame': 15},
                    {'text': 'mặn', 'start_frame': 15, 'end_frame': 30},
                    {'text': 'huyết', 'start_frame': 45, 'end_frame': 65},
                ],
                'visual_assets': [{'path': 'assets/evidence-r01.svg', 'role': 'chart'}],
            },
            {
                'id': 'S02',
                'start_frame': 90,
                'duration_frames': 120,
                'visual': 'source_card',
                'script_line_id': 'L02',
                'claim_id': 'C01',
                'chapter_id': 'CH02',
                'source_marker': '[1]',
                'on_screen_text': 'Giảm muối mỗi ngày',
                'narration': 'Giảm muối giúp kiểm soát huyết áp.',
                'beats': [],
                'entrances': [],
                'words': [],
                'visual_assets': [],
            },
        ],
    }), encoding='utf-8')
    (renders / 'scene-timing.json').write_text(json.dumps({
        'schema_version': '1.0',
        'fps': 30,
        'pad_frames': 9,
        'scenes': [
            {'scene_id': 'S01', 'script_line_id': 'L01', 'audio_ms': 2700, 'start_frame': 0, 'duration_frames': 90},
            {'scene_id': 'S02', 'script_line_id': 'L02', 'audio_ms': 3500, 'start_frame': 90, 'duration_frames': 120},
        ],
    }), encoding='utf-8')
    (renders / 'render-manifest.json').write_text(json.dumps({
        'sfx': [{'scene': 'S02', 'id': 'whoosh-soft', 'at': 0, 'time': 3.0, 'volume': 0.2}],
    }), encoding='utf-8')
    write_yaml_atomic(rev / pr.LOG, {
        'version': 1,
        'submitted': 0,
        'rounds': [{
            'round': 1,
            'render_sha256': 'a' * 64,
            'passed': False,
            'scores': dict.fromkeys(pr.CRITERIA, 8),
            'summary': 'Có 1 điểm cần chỉnh.',
            'issues': [{
                'at': 'S02@00:04',
                'criterion': 'hinh_ro',
                'problem': 'Chữ hơi nhỏ',
                'fix': 'Tăng cỡ chữ',
                'fixable': True,
            }],
            'checked': [],
            'decisions': [],
        }],
    })
    (rev / 'reviews/pronunciation-qa.json').write_text(json.dumps({
        'status': 'flagged',
        'blocked': False,
        'lines': [{'id': 'L01'}],
        'flags': [{'line': 'L01', 'script_word': 'natri', 'heard': 'na-ti', 'start': 1.0}],
    }), encoding='utf-8')
    write_yaml_atomic(rev / 'reviews/changes/20261119-requested.yaml', {
        'at': '2026-11-19T10:00:00+07:00',
        'by': 'doctor-chat',
        'kind': 'edit_production',
        'brief': 'Chỉnh màu cảnh S01',
        'context': {'scene': 'S01', 'time_s': 1},
        'applied': False,
    })
    visual_dir = rev / 'reviews/visual'
    visual_dir.mkdir(parents=True, exist_ok=True)
    (visual_dir / 'final-contact-sheet-001.jpg').write_bytes(b'\xff\xd8\xff\xe0fake-jpg')
    write_yaml_atomic(visual_dir / 'final-contact-sheets.yaml', {
        'sheets': [{'path': 'reviews/visual/final-contact-sheet-001.jpg', 'sha256': 'x'}],
        'sample_frames': [0, 45, 150],
    })

    def check(srv):
        st, raw = request(srv, 'GET', f'/api/project/{project.name}/bundle')
        assert st == 200
        fi = json.loads(raw)['frame_inspector']
        assert fi['fps'] == 30
        assert fi['total_frames'] == 210
        assert fi['duration_s'] == 7.0
        assert fi['format_profile'] == 'youtube_long'
        assert len(fi['scenes']) == 2
        s1, s2 = fi['scenes']
        assert s1['id'] == 'S01' and s1['index'] == 0
        assert s1['start_frame'] == 0 and s1['end_frame'] == 90 and s1['duration_frames'] == 90
        assert s1['audio_ms'] == 2700
        assert s1['anatomy']['subject'] == 'liver_organ'
        assert s1['beats'][0]['abs_frame'] == 45
        assert s1['entrances'][0]['abs_frame'] == 10
        assert s1['words'][1]['text'] == 'mặn'
        assert s1['open_change'] is True
        assert s2['open_change'] is False
        assert fi['sfx'][0]['id'] == 'whoosh-soft' and fi['sfx'][0]['frame'] == 90
        kinds = {m['kind']: m for m in fi['markers']}
        assert kinds['issue']['frame'] == 120 and kinds['issue']['scene'] == 'S02'
        assert kinds['pronunciation']['frame'] == 30 and kinds['pronunciation']['scene'] == 'S01'
        assert kinds['open_change']['frame'] == 0 and kinds['open_change']['scene'] == 'S01'
        assert fi['contact_sheets']['sample_frames'] == [0, 45, 150]
        assert fi['contact_sheets']['sheets'][0]['url'] == f'/media/{project.name}/review-sheet/final-contact-sheet-001.jpg'

    _with_server(tmp_path, check)

    # Fallback when render-input.json is absent: reads storyboard.yaml & renders/sfx.json
    fb_proj = _create_named_v2_project(tmp_path / 'projects_fb', 'fb-topic', 'draft_ready')
    fb_rev = fb_proj / 'revisions/001'
    write_yaml_atomic(fb_rev / 'storyboard/storyboard.yaml', {
        'schema_version': '1.0',
        'title': 'Fallback',
        'format_profile': 'vertical_clip',
        'scenes': [{
            'id': 'S01',
            'start_frame': 0,
            'duration_frames': 120,
            'narration': 'Uống đủ nước mỗi ngày giúp thận khỏe.',
            'visual': 'whiteboard',
            'on_screen_text': 'Uống đủ nước',
            'beats': [{'at': 'mỗi ngày', 'focus': 'overview', 'labels': []}],
        }],
    })
    (fb_rev / 'renders').mkdir(parents=True, exist_ok=True)
    (fb_rev / 'renders/sfx.json').write_text(
        json.dumps([{'scene': 'S01', 'id': 'chime-soft', 'at': 1.0, 'time': 1.0, 'volume': 0.2}]),
        encoding='utf-8',
    )
    fb_fi = dashboard._frame_inspector_payload(fb_rev, fb_proj.name, [], None, {})
    assert fb_fi['format_profile'] == 'vertical_clip'
    assert fb_fi['total_frames'] == 120
    assert fb_fi['scenes'][0]['beats'][0]['start_frame'] is not None
    assert fb_fi['sfx'][0]['id'] == 'chime-soft' and fb_fi['sfx'][0]['frame'] == 30


def test_review_sheet_route_serves_valid_images_and_blocks_traversal(tmp_path):
    project = _create_named_v2_project(tmp_path / 'projects', 'sheet-topic', 'awaiting_video_review')
    rev = project / 'revisions/001'
    visual_dir = rev / 'reviews/visual'
    visual_dir.mkdir(parents=True, exist_ok=True)
    jpg_bytes = b'\xff\xd8\xff\xe0sheet-data'
    (visual_dir / 'final-contact-sheet-001.jpg').write_bytes(jpg_bytes)
    (visual_dir / 'sub').mkdir()
    (visual_dir / 'sub/nested.jpg').write_bytes(jpg_bytes)
    (visual_dir / 'final-contact-sheets.yaml').write_text('sheets: []\n', encoding='utf-8')
    (rev / 'reviews/secret.jpg').write_bytes(b'secret')

    def check(srv):
        port = srv.server_address[1]
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('GET', f'/media/{project.name}/review-sheet/final-contact-sheet-001.jpg',
                     headers={'Host': f'127.0.0.1:{port}'})
        resp = conn.getresponse()
        body = resp.read()
        ctype = resp.getheader('Content-Type')
        conn.close()
        assert resp.status == 200
        assert body == jpg_bytes
        assert ctype == 'image/jpeg'

        for bad_path in (
            f'/media/{project.name}/review-sheet/missing.jpg',
            f'/media/{project.name}/review-sheet/final-contact-sheets.yaml',
            f'/media/{project.name}/review-sheet/sub/nested.jpg',
            f'/media/{project.name}/review-sheet/..%2Fsecret.jpg',
            f'/media/{project.name}/review-sheet/..%2F..%2Fproject.yaml',
        ):
            assert request(srv, 'GET', bad_path)[0] == 404, bad_path

    _with_server(tmp_path, check)


def test_html_workshop_avatar_redesign_contract():
    html = dashboard.HTML_PATH.read_text(encoding='utf-8')
    avatar_ids = (
        'researcher', 'scout', 'medical_expert', 'writer', 'storyboard_director', 'voice_director',
        'script_critic', 'art_director', 'editor', 'product_critic', 'copywriter', 'shorts_producer',
        'coordinator', 'coordinator_senior', 'feedback_analyst', 'repair_engineer',
        'gate_medical', 'gate_video',
    )
    block = html[html.index('const WS_AVATARS = {'):html.index('function wsShade(')]
    for avatar_id in avatar_ids:
        assert f'{avatar_id}:{{' in block, avatar_id
    for style in ("'side'", "'bob'", "'bun'", "'ponytail'", "'curly'", "'undercut'", "'crop'", "'long'"):
        assert f'style:{style}' in block, style
    for fn in ('function wsPersonSvg(', 'function wsHairBackSvg(', 'function wsHairFrontSvg(',
               'function wsOutfitSvg(', 'function wsFaceSvg(', 'function wsArmSvg(', 'function wsGateEmptySvg('):
        assert fn in html, fn
    # Accessories are worn by the person, not drawn as detached props.
    prop_block = html[html.index('function wsPropSvg('):html.index('function wsIsoSvg(')]
    assert 'M90 25c0-6 20-6 20 0' not in prop_block
    assert 'M110 28l-5 5' not in prop_block
    # The old dashed placeholder circle for an empty gate is gone; the armchair replaces it.
    assert 'stroke-dasharray="3 2.2"' not in html
    assert 'ws-gate-armchair' in html
    # Roomier card and stage styles, with a light-theme counterpart; animation contracts are preserved.
    assert '.ws-iso-stage{width:100%;height:110px' in html
    assert '.ws-iso-svg{width:100%;height:110px;max-width:196px' in html
    assert 'min-height:192px;padding:10px 11px 11px' in html
    assert 'border-radius:14px;background:var(--ws-station-bg)' in html
    assert 'html[data-theme="light"] .ws-iso-stage{' in html
    for contract in ('ws-person-bob', 'ws-arm-l', 'ws-arm-r', 'translate(124,64)', 'ws-dossier-active',
                     'ws-scr-bar', 'ws-mach-gear', 'ws-mach-progress', 'ws-badge-dot'):
        assert contract in html, contract
    # The NLE video timeline from the previous task stays intact.
    for nle in ('id="pv-nle-timeline"', 'id="pv-transport"', 'id="pv-frame-inspector"', 'id="pv-playhead"',
                'function wireVideoNle('):
        assert nle in html, nle


def test_api_state_and_existing_dashboard_rejects_foreign_http(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    def check(srv):
        status, body = request(srv, 'GET', '/api/state')
        assert status == 200
        payload = json.loads(body)
        assert isinstance(payload['projects'], list)
        assert 'xuong' in payload
        assert dashboard.existing_dashboard(srv.server_address[1]) is True

    _with_server(tmp_path, check)

    class ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(501)
            self.end_headers()

        def log_message(self, *args):
            pass

    foreign = ThreadingHTTPServer(('127.0.0.1', 0), ForeignHandler)
    t = threading.Thread(target=foreign.serve_forever, daemon=True)
    t.start()
    try:
        assert dashboard.existing_dashboard(foreign.server_address[1]) is False
    finally:
        foreign.shutdown()
        foreign.server_close()


def test_serve_falls_back_from_busy_default_port_and_persists_server_state(tmp_path, monkeypatch):
    import socket
    import time
    import urllib.request

    # Pick an available contiguous port range to stand in for 8765..8768 without touching real port 8765.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(('127.0.0.1', 0))
    base_port = probe.getsockname()[1]
    probe.close()

    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        blocker.bind(('127.0.0.1', base_port))
        blocker.listen(1)
    except OSError:
        blocker.close()
        pytest.skip('Ephemeral base port not free')

    monkeypatch.setattr(dashboard, 'DEFAULT_PORT', base_port)
    monkeypatch.setattr(dashboard, 'FALLBACK_PORT_END', base_port + 5)
    from healthvideo.workflows import telegram_bot
    monkeypatch.setattr(telegram_bot, 'ensure_background', lambda root: None)

    started_urls = []
    orig_write = dashboard.write_server_state
    recorded = {}

    def capture_state(root, port, url):
        path = orig_write(root, port, url)
        recorded['state'] = json.loads(path.read_text(encoding='utf-8'))
        return path

    monkeypatch.setattr(dashboard, 'write_server_state', capture_state)

    def serve_thread():
        dashboard.serve(tmp_path, port=base_port, open_browser=False, echo=started_urls.append)

    try:
        # Start serve in background; once state file appears, verify find_running_dashboard & reuse, then quit.
        t = threading.Thread(target=serve_thread, daemon=True)
        t.start()
        deadline = time.monotonic() + 10
        while 'state' not in recorded and time.monotonic() < deadline:
            time.sleep(0.05)
        assert 'state' in recorded
        bound_port = recorded['state']['port']
        assert base_port < bound_port <= base_port + 5
        assert recorded['state']['url'] == f'http://127.0.0.1:{bound_port}/'
        assert dashboard.find_running_dashboard(tmp_path, port=base_port) == (
            bound_port,
            f'http://127.0.0.1:{bound_port}/',
        )

        # Second serve() call with default port reuses the fallback port instead of failing.
        reused = []
        dashboard.serve(tmp_path, port=base_port, open_browser=False, echo=reused.append)
        assert reused == [f'App đã mở sẵn: http://127.0.0.1:{bound_port}/']

        # Read token from HTML and trigger app/quit to cleanly stop the server.
        html = urllib.request.urlopen(f'http://127.0.0.1:{bound_port}/', timeout=2).read().decode('utf-8')
        token = html.split("TOKEN = '", 1)[1].split("'", 1)[0]
        req = urllib.request.Request(
            f'http://127.0.0.1:{bound_port}/api/app/quit',
            data=b'{}',
            headers={'Content-Type': 'application/json', 'X-Dashboard-Token': token},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            assert resp.status == 200
        t.join(timeout=5)
        assert not dashboard.server_state_path(tmp_path).exists()
    finally:
        blocker.close()


def test_dashboard_server_does_not_shadow_existing_http_server_on_windows(tmp_path, monkeypatch):
    import time
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class ForeignHttpHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(501)
            self.end_headers()

        def log_message(self, *args):
            pass

    # HTTPServer has allow_reuse_address=True by default (like recv.py).
    foreign = HTTPServer(('127.0.0.1', 0), ForeignHttpHandler)
    base_port = foreign.server_address[1]
    ft = threading.Thread(target=foreign.serve_forever, daemon=True)
    ft.start()

    monkeypatch.setattr(dashboard, 'DEFAULT_PORT', base_port)
    monkeypatch.setattr(dashboard, 'FALLBACK_PORT_END', base_port + 5)
    from healthvideo.workflows import telegram_bot
    monkeypatch.setattr(telegram_bot, 'ensure_background', lambda root: None)

    recorded = {}
    orig_write = dashboard.write_server_state

    def capture_state(root, port, url):
        path = orig_write(root, port, url)
        recorded['state'] = json.loads(path.read_text(encoding='utf-8'))
        return path

    monkeypatch.setattr(dashboard, 'write_server_state', capture_state)

    try:
        t = threading.Thread(
            target=lambda: dashboard.serve(tmp_path, port=base_port, open_browser=False, echo=lambda _: None),
            daemon=True,
        )
        t.start()
        deadline = time.monotonic() + 10
        while 'state' not in recorded and time.monotonic() < deadline:
            time.sleep(0.05)
        assert 'state' in recorded
        bound_port = recorded['state']['port']
        assert bound_port > base_port

        # Verify /api/state works on the fallback port while the foreign server keeps answering 501.
        with urllib.request.urlopen(f'http://127.0.0.1:{bound_port}/api/state', timeout=2) as resp:
            assert resp.status == 200
            assert isinstance(json.loads(resp.read().decode('utf-8'))['projects'], list)

        html = urllib.request.urlopen(f'http://127.0.0.1:{bound_port}/', timeout=2).read().decode('utf-8')
        token = html.split("TOKEN = '", 1)[1].split("'", 1)[0]
        req = urllib.request.Request(
            f'http://127.0.0.1:{bound_port}/api/app/quit',
            data=b'{}',
            headers={'Content-Type': 'application/json', 'X-Dashboard-Token': token},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            assert resp.status == 200
        t.join(timeout=5)
    finally:
        foreign.shutdown()
        foreign.server_close()


def test_dashboard_server_persists_token_across_restarts(tmp_path) -> None:
    srv1 = dashboard.DashboardServer(tmp_path, 0, agents=list, actions={})
    try:
        tok1 = srv1.token
        token_file = tmp_path / 'cache/dashboard-token.txt'
        assert token_file.is_file()
        assert token_file.read_text(encoding='utf-8').strip() == tok1
    finally:
        srv1.server_close()

    srv2 = dashboard.DashboardServer(tmp_path, 0, agents=list, actions={})
    try:
        assert srv2.token == tok1
    finally:
        srv2.server_close()


@pytest.mark.usefixtures("wakeup_stamp_only")
def test_overview_includes_repair_retry_after_and_escalation_actions(tmp_path, monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from healthvideo.domain.gate_review import GateKind
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows import (
        chat,
        dashboard_operations,
        production_retry,
    )
    from healthvideo.workflows.gate_review import approve_gate
    from tests.helpers import create_v2_project_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    approve_gate(project, GateKind.MEDICAL, reviewer='BS Tu', now=datetime.now(UTC))
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True, exist_ok=True)
    future_iso = (datetime.now(UTC) + timedelta(minutes=15)).isoformat()
    write_hold_yaml(logs / 'leader-repair.yaml', {
        'revision': '001',
        'phase': 'needs_attention',
        'attempts': 2,
        'attempts_before_incident': 0,
        'attention_reason': 'Hết lượt tự sửa',
        'diagnosis': {'cause': 'Lỗi render SVG'},
    })
    production_retry.record_failure(
        tmp_path,
        project,
        WorkflowState.MEDICALLY_APPROVED,
        RuntimeError('temporary provider timeout'),
    )
    prod_retry_file = logs / 'production-retry.yaml'
    prod_rec = read_hold_yaml(prod_retry_file)
    assert prod_rec['retry_after'] != future_iso
    write_block_fixture(logs / 'blocked.txt', 'bước produce lỗi: timeout', encoding='utf-8')
    q = legacy_doctor_question(
        tmp_path,
        project.name,
        station='repair',
        kind='escalation',
        question='Cần quyết định của bác sĩ.',
        options=[
            {'id': 'retry_repair_cycle', 'label': 'Thử lại', 'detail': ''},
            {'id': 'reopen_or_delegate', 'label': 'Giao sửa', 'detail': ''},
            {'id': 'pause_project', 'label': 'Tạm dừng', 'detail': ''},
        ],
        fingerprint='esc-ov-1',
    )

    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(chat, 'start', lambda *a, **k: None)
    ov = dashboard.overview(tmp_path)
    card = next(p for p in ov['projects'] if p['slug'] == project.name)
    assert card['repair']['phase'] == 'needs_attention'
    assert card['repair']['attempts'] == 2
    assert card['repair']['detail'] == 'Lỗi render SVG'
    assert card['retry_after'] == prod_rec['retry_after']

    monkeypatch.setattr(dashboard_operations, '_retry_api', lambda: production_retry)
    with pytest.raises(ValueError, match='luồng tự xử lý'):
        dashboard.answer_doctor_question(tmp_path, project.name, {
            'question_id': q['id'],
            'option_id': 'retry_repair_cycle',
            'text': '',
            'expected_revision': '001',
        })
    assert not (project / 'chat.jsonl').exists()


@pytest.mark.parametrize('explicit_delegate', [False, True])
@pytest.mark.usefixtures("fake_factory_wake")
def test_dashboard_rejects_legacy_storyboard_escalation_choices(tmp_path, monkeypatch, explicit_delegate):
    from datetime import UTC, datetime

    from healthvideo.storage.files import write_yaml_atomic
    from healthvideo.workflows import (
        chat,
        product_review,
    )
    from healthvideo.workflows.gate_review import GateKind, approve_gate
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    rev = project / 'revisions/001'
    logs = tmp_path / 'topics/logs' / project.name
    logs.mkdir(parents=True)
    write_block_fixture(logs / 'blocked.txt', 'Review budget exhausted: product; 3/3', encoding='utf-8')
    write_yaml_atomic(rev / product_review.LOG, {'rounds': [{
        'round': 3, 'passed': False, 'issues': [
            {'issue_id': f'PR1-{i:02d}', 'criterion': 'hinh_ro', 'at': 'S05@00:48',
             'problem': 'Bố cục khó đọc.', 'fix': 'Chỉnh bố cục.', 'fixable': False, 'edits': []}
            for i in (1, 3, 6)
        ],
    }]})
    direction = 'Chỉnh storyboard/storyboard.yaml theo PR1-01, PR1-03 và PR1-06.'
    option = {'id': 'retry_repair_cycle', 'label': 'Chỉnh phần trình bày', 'direction': direction}
    if explicit_delegate:
        option.update(id='opt-1', action='delegate', delegate_role='storyboard_director')
    q = legacy_doctor_question(
        tmp_path, project.name, station='repair', kind='escalation', question='Chọn cách sửa.',
        options=[option, {'id': 'pause_project', 'label': 'Tạm dừng'}],
    )
    guidance_path = logs / 'leader-guidance.yaml'
    seen = []
    original_wake = factory.wake_background
    monkeypatch.setattr(chat, 'start', lambda *_: None)

    def wake(root):
        seen.append(read_yaml(guidance_path) if guidance_path.is_file() else None)
        original_wake(root)

    monkeypatch.setattr(factory, 'wake_background', wake)
    payload = {'question_id': q['id'], 'option_id': option['id'], 'expected_revision': '001'}
    with pytest.raises(ValueError, match='luồng tự xử lý'):
        dashboard.answer_doctor_question(tmp_path, project.name, payload)
    assert not (project / 'chat.jsonl').exists()


@pytest.mark.parametrize(('selected_role', 'busy_boundary'), [
    ('storyboard_director', False), ('editor', False), ('pause_project', False), ('storyboard_director', True),
])
def test_dashboard_rejects_legacy_escalation_even_during_an_active_step(tmp_path, monkeypatch, selected_role, busy_boundary):
    from dataclasses import replace
    from datetime import UTC, datetime

    from healthvideo.storage.files import canonical_json_hash, write_yaml_atomic
    from healthvideo.workflows import (
        chat,
        incidents,
        product_review,
        review_budget,
        runner,
    )
    from healthvideo.workflows import repair_service as repair
    from healthvideo.workflows.gate_review import GateKind, approve_gate
    from tests.helpers import create_long_form_project_fixture

    project = create_long_form_project_fixture(tmp_path / 'projects')
    approve_gate(project, GateKind.MEDICAL, reviewer='Fixture', now=datetime.now(UTC))
    manifest_path = project / 'project.yaml'
    write_yaml_atomic(manifest_path, {**read_yaml(manifest_path), 'state': 'production_in_progress'})
    layout = repair.resolve_project_layout(project)
    rev, slug = layout.artifact_root, project.name
    logs = tmp_path / 'topics/logs' / slug
    logs.mkdir(parents=True)
    detail = 'duyệt sản phẩm lỗi: Trạm 12 chưa đạt; lỗi vượt phạm vi thợ dựng.'
    write_block_fixture(logs / 'blocked.txt', detail, encoding='utf-8')
    write_yaml_atomic(rev / product_review.RENDER_MANIFEST, {'input_hash': 'render-5'})
    budget_path = rev / review_budget.LEDGER
    write_yaml_atomic(budget_path, {'version': 1, 'stages': {'product': [
        {'event_id': f'legacy:{i}', 'recorded_result': {'passed': False}} for i in range(5)
    ]}})
    for i in range(3):
        review_budget.grant_extra_round(rev, 'product', source='doctor', issue_key='PR3-01', grant_id=f'g{i}')
    status = review_budget.review_budget_status(rev, 'product')
    assert (status['used'], status['limit']) == (5, 6)
    write_yaml_atomic(rev / product_review.LOG, {'rounds': [{
        'round': 5, 'passed': False, 'summary': 'Cần chỉnh bố cục.', 'issues': [
            {'issue_id': 'PR3-01', 'criterion': 'hinh_ro', 'at': 'S09@00:30',
             'problem': 'Bảng khó đọc.', 'fix': 'Chỉnh bố cục.', 'fixable': False, 'edits': []},
        ],
    }]})
    raw = repair._blocked_incident(tmp_path, slug, layout, detail)
    evidence = repair._editorial_evidence(layout, raw, detail)
    failure = replace(raw, input_hash=canonical_json_hash(evidence), klass='doctor_decision')
    incidents.record_evidence(tmp_path, slug, failure)
    direction = 'Chỉnh bố cục storyboard/storyboard.yaml ở S05–S06.'
    options = repair._build_doctor_options({'doctor_options': [
        {'label': role, 'action': 'delegate', 'delegate_role': role, 'direction': direction}
        for role in ('storyboard_director', 'editor')
    ]})
    question = legacy_doctor_question(
        tmp_path, slug, station='repair', kind='escalation', question='Chọn cách sửa trình bày.',
        signature='repair:station12_presentation_budget', options=options, incident=failure,
        context=repair._editorial_context(evidence, detail),
    )
    option_id = {'storyboard_director': 'opt-1', 'editor': 'opt-2', 'pause_project': 'pause_project'}[selected_role]
    monkeypatch.setattr(factory, 'wake_background', lambda _: None)
    monkeypatch.setattr(chat, 'start', lambda *_: None)
    delegate = repair._delegate_content_fix
    before_guidance = []

    def observe_delegate(*args, **kwargs):
        before_guidance.append((
            runner._waiting_for_repair_idle(tmp_path, slug, layout.manifest.state),
            incidents.preview_decision(tmp_path, slug, failure).action,
        ))
        if busy_boundary and len(before_guidance) == 1:
            with chat.step_boundary(tmp_path, slug):
                return delegate(*args, **kwargs)
        return delegate(*args, **kwargs)

    monkeypatch.setattr(repair, '_delegate_content_fix', observe_delegate)
    with pytest.raises(ValueError, match='luồng tự xử lý'):
        dashboard.answer_doctor_question(tmp_path, slug, {
            'question_id': question['id'], 'option_id': option_id, 'expected_revision': '001',
        })
    assert not (project / 'chat.jsonl').exists()


def test_repair_summary_hides_stale_interrupted_when_project_not_blocked(tmp_path):

    roles = dashboard._role_names()
    logs = tmp_path / 'topics/logs/topic-a'
    logs.mkdir(parents=True)
    write_hold_yaml(logs / 'leader-repair.yaml', {
        'revision': '001',
        'phase': 'interrupted',
        'attempts': 0,
        'error': 'Tiến trình chẩn đoán lỗi bị gián đoạn trước khi hoàn tất; đã hoàn lượt.',
    })
    assert dashboard._project_repair_summary(tmp_path, 'topic-a', roles) is None

    write_hold_yaml(logs / 'leader-repair.yaml', {
        'revision': '001',
        'phase': 'diagnosing',
        'attempts': 1,
    })
    summary = dashboard._project_repair_summary(tmp_path, 'topic-a', roles)
    assert summary is not None and summary['phase'] == 'diagnosing'


def test_media_head_and_open_range_chunking_and_lite_bundle(tmp_path):
    """HEAD /media returns 200+Accept-Ranges, open-ended Range caps at 4 MiB, and lite/tab bundle hides dot-revisions."""
    from urllib.request import Request, urlopen

    project = create_v2_project_fixture(tmp_path / 'projects', state='awaiting_medical_review')
    rev_dir = project / 'revisions/001'
    # Create a hidden staging dir that must be excluded from revisions
    (project / 'revisions/.001.draft-abc123').mkdir(parents=True, exist_ok=True)
    renders = rev_dir / 'renders'
    renders.mkdir(parents=True, exist_ok=True)
    mp4 = renders / 'video.mp4'
    big_size = 5 * 1024 * 1024  # 5 MiB > 4 MiB chunk cap
    mp4.write_bytes(b'\x00' * big_size)

    with dashboard.DashboardServer(tmp_path, 0, token='tok-head') as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. HEAD /media/.../video.mp4
            req = Request(f'{server.url}media/{project.name}/video.mp4', method='HEAD')
            with urlopen(req) as resp:
                assert resp.status == 200
                assert resp.headers.get('Accept-Ranges') == 'bytes'
                assert resp.headers.get('Content-Type') == 'video/mp4'
                assert int(resp.headers.get('Content-Length') or 0) == big_size
                assert resp.read() == b''

            # 2. Open-ended Range: bytes=0- caps at 4 MiB
            req_r = Request(
                f'{server.url}media/{project.name}/video.mp4',
                headers={'Range': 'bytes=0-'},
            )
            with urlopen(req_r) as resp:
                assert resp.status == 206
                assert resp.headers.get('Content-Range') == f'bytes 0-{4 * 1024 * 1024 - 1}/{big_size}'
                assert int(resp.headers.get('Content-Length') or 0) == 4 * 1024 * 1024

            # 3. Lite bundle + lazy tab=video + hidden dot-dir excluded from revisions
            with urlopen(f'{server.url}api/project/{project.name}/bundle?lite=1') as resp:
                lite_data = json.loads(resp.read().decode('utf-8'))
            assert lite_data['lite'] is True
            assert lite_data['revisions'] == ['001']
            assert lite_data['frame_inspector'] is None
            assert lite_data['counts']['media'] == 1

            with urlopen(f'{server.url}api/project/{project.name}/bundle?tab=video') as resp:
                vid_data = json.loads(resp.read().decode('utf-8'))
            assert vid_data['tab'] == 'video'
            assert len(vid_data['media']) == 1
            assert 'frame_inspector' in vid_data
        finally:
            server.shutdown()


def test_server_cache_invalidates_on_file_change_ttl_and_poll(tmp_path, monkeypatch):
    """Cached endpoints reuse results within TTL, recompute on mtime/size change or TTL expiry, and /api/poll merges them."""
    now_t = [100.0]
    calls = {'state': 0, 'overview': 0, 'medanim': 0, 'inbox': 0}

    orig_snapshot = dashboard.snapshot
    orig_overview = dashboard.overview
    orig_medanim = dashboard.medanim_catalog_payload
    orig_inbox = dashboard.dashboard_operations.research_inbox_payload

    def counted_snapshot(root, *, agents=None):
        calls['state'] += 1
        return orig_snapshot(root, agents=agents)

    def counted_overview(root):
        calls['overview'] += 1
        return orig_overview(root)

    def counted_medanim(root):
        calls['medanim'] += 1
        return orig_medanim(root)

    def counted_inbox(root):
        calls['inbox'] += 1
        return orig_inbox(root)

    monkeypatch.setattr(dashboard, 'snapshot', counted_snapshot)
    monkeypatch.setattr(dashboard, 'overview', counted_overview)
    monkeypatch.setattr(dashboard, 'medanim_catalog_payload', counted_medanim)
    monkeypatch.setattr(dashboard.dashboard_operations, 'research_inbox_payload', counted_inbox)

    with dashboard.DashboardServer(tmp_path, 0, token='tok-cache') as server:
        server._cache = dashboard._ResponseCache(clock=lambda: now_t[0])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # First requests compute once; immediate repeats hit cache.
            for ep in ('/api/state', '/api/overview', '/api/medanim', '/api/research/inbox'):
                assert request(server, 'GET', ep)[0] == 200
                assert request(server, 'GET', ep)[0] == 200
            assert calls == {'state': 1, 'overview': 1, 'medanim': 1, 'inbox': 1}

            # /api/poll reuses cached state & overview without recomputing.
            status_poll, body_poll = request(server, 'GET', '/api/poll')
            assert status_poll == 200
            poll_data = json.loads(body_poll)
            assert set(poll_data) == {'status', 'overview', 'activity', 'company'}
            assert calls['state'] == 1 and calls['overview'] == 1

            # File change invalidates immediately even within TTL.
            inbox_dir = tmp_path / 'topics' / 'inbox'
            inbox_dir.mkdir(parents=True, exist_ok=True)
            (inbox_dir / 'new-topic.dossier.yaml').write_text('slug: new-topic\n', encoding='utf-8')
            assert request(server, 'GET', '/api/research/inbox')[0] == 200
            assert calls['inbox'] == 2

            # TTL expiry forces recomputation even when files are untouched.
            now_t[0] += dashboard._CACHE_TTL_MEDIA + 0.5
            assert request(server, 'GET', '/api/state')[0] == 200
            assert request(server, 'GET', '/api/medanim')[0] == 200
            assert calls['state'] == 2 and calls['medanim'] == 2
        finally:
            server.shutdown()


def test_project_progress_in_poll_state_overview_and_bundle_with_render_log(tmp_path, monkeypatch):
    from healthvideo.storage.files import write_yaml_atomic

    project = create_v2_project_fixture(tmp_path / 'projects')
    manifest_data = read_yaml(project / 'project.yaml')
    manifest_data['state'] = 'production_in_progress'
    manifest_data['side_state'] = None
    write_yaml_atomic(project / 'project.yaml', manifest_data)
    video_mp4 = project / 'revisions/001/renders/video.mp4'
    if video_mp4.exists():
        video_mp4.unlink()
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: tmp_path / 'config' / 'approver-pin.json')

    with dashboard.DashboardServer(tmp_path, 0, token='tok-prog') as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            st, body = request(srv, 'GET', '/api/poll')
            assert st == 200
            poll = json.loads(body)
            st_proj = poll['status']['projects'][0]['progress']
            ov_proj = poll['overview']['projects'][0]['progress']
            assert st_proj['percent'] == 45
            assert ov_proj['percent'] == 45
            assert ov_proj['status'] == 'running'
            assert ov_proj['stage_name'] == 'Sản xuất'
            assert ov_proj['updated_hhmm']

            # Writing a Remotion render log invalidates cache and updates progress via /api/poll.
            render_dir = tmp_path / 'topics' / 'logs' / 'render'
            render_dir.mkdir(parents=True, exist_ok=True)
            log_file = render_dir / '20261124T213000000000.log'
            log_file.write_text(
                f'pnpm render --output projects/{project.name}/revisions/001/out.mp4\n\nRendered 600/1000\n',
                encoding='utf-8',
            )
            st2, body2 = request(srv, 'GET', '/api/poll')
            assert st2 == 200
            poll2 = json.loads(body2)
            # 45 + 10 (TTS) + 60% of 30 (render) = 73
            assert poll2['overview']['projects'][0]['progress']['percent'] == 73
            assert poll2['overview']['projects'][0]['progress']['sub_percent'] == 60

            st_b, body_b = request(srv, 'GET', f'/api/project/{project.name}/bundle?lite=1')
            assert st_b == 200
            bundle = json.loads(body_b)
            assert bundle['progress']['percent'] == 73
        finally:
            srv.shutdown()


def test_gate_payload_lists_valid_ids(tmp_path, monkeypatch):
    from healthvideo.approver_pin import set_pin
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.storage.files import write_yaml_atomic
    from tests.helpers import write_critic_review_fixture

    project = create_v2_project_fixture(tmp_path / 'projects', state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / 'revisions/001'
    write_yaml_atomic(
        rev / 'script/script.yaml',
        {
            'schema_version': '1.0',
            'title': 'Ăn mặn',
            'lines': [
                {'id': 'L01', 'text': 'Ăn mặn làm tăng huyết áp.'},
                {'id': 'L02', 'text': 'Giảm muối giúp bảo vệ tim mạch.'},
            ],
        },
    )
    write_yaml_atomic(
        rev / 'storyboard/storyboard.yaml',
        {
            'schema_version': '1.0',
            'title': 'Ăn mặn',
            'scenes': [
                {'id': 'S01', 'start_frame': 0, 'duration_frames': 90, 'script_line_id': 'L01', 'narration': 'Cảnh một.'},
                {'id': 'S02', 'start_frame': 90, 'duration_frames': 90, 'script_line_id': 'L02', 'narration': 'Cảnh hai.'},
            ],
        },
    )
    write_critic_review_fixture(project)
    pin_file = tmp_path / 'config' / 'approver-pin.json'
    set_pin('918273', path=pin_file)
    monkeypatch.setattr(factory, 'running_pid', lambda _: 1)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: pin_file)

    with dashboard.DashboardServer(tmp_path, 0, token='tok') as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            expected_lines = [
                {'id': 'L01', 'excerpt': 'Ăn mặn làm tăng huyết áp.'},
                {'id': 'L02', 'excerpt': 'Giảm muối giúp bảo vệ tim mạch.'},
            ]
            expected_scenes = [
                {'id': 'S01', 'excerpt': 'Cảnh một.'},
                {'id': 'S02', 'excerpt': 'Cảnh hai.'},
            ]
            ov = json.loads(request(srv, 'GET', '/api/overview')[1])
            st = json.loads(request(srv, 'GET', '/api/status')[1])
            card_payload = json.loads(request(srv, 'GET', f'/api/project/{project.name}/card')[1])
            bundle = json.loads(request(srv, 'GET', f'/api/project/{project.name}/bundle')[1])

            for payload in (
                ov['projects'][0],
                st['projects'][0],
                card_payload,
                bundle,
                bundle['card'],
            ):
                assert payload['line_ids'] == expected_lines
                assert payload['scene_ids'] == expected_scenes

            # Unknown ID via POST decide is rejected before writing any rejection file.
            bad_status, bad_body = post_json(
                srv,
                f'/api/project/{project.name}/decide',
                {
                    'action': 'reject',
                    'revision': '001',
                    'reviewer': 'BS An',
                    'reason': 'Sửa lại',
                    'line_ids': ['L99'],
                    'resume': 1,
                    'pin': '918273',
                },
            )
            assert bad_status == 400
            assert 'L99' in bad_body['error']
            assert not list((rev / 'reviews/medical').glob('*-rejected*.yaml'))

            # Valid line_ids/scene_ids arrays in POST body succeed and scope the rejection reason.
            ok_status, _ = post_json(
                srv,
                f'/api/project/{project.name}/decide',
                {
                    'action': 'reject',
                    'revision': '001',
                    'reviewer': 'BS An',
                    'reason': 'Diễn đạt rõ hơn',
                    'line_ids': ['L02'],
                    'scene_ids': ['S01'],
                    'resume': 1,
                    'pin': '918273',
                },
            )
            assert ok_status == 200
            rej = read_yaml(next((rev / 'reviews/medical').glob('*-rejected*.yaml')))
            assert 'L02' in rej['reason'] and 'S01' in rej['reason']
        finally:
            srv.shutdown()


def test_api_state_includes_stalls_and_survives_watcher_error(tmp_path, monkeypatch):
    from datetime import UTC, date, datetime, timedelta

    from healthvideo.domain.queue import QueueEntry
    from healthvideo.storage.queue import add_to_queue
    from healthvideo.workflows import stall_watch

    add_to_queue(
        tmp_path,
        QueueEntry(
            slug='muoi-va-huyet-ap-v2',
            title='Chủ đề đứng yên',
            question='Câu hỏi?',
            doctor_note='',
            added=date(2026, 12, 1),
        ),
    )
    project = create_v2_project_fixture(
        tmp_path / 'projects',
        state='draft_ready',
    )
    old_ts = (datetime.now(UTC) - timedelta(hours=5)).timestamp()
    os.utime(project / 'project.yaml', (old_ts, old_ts))
    monkeypatch.setattr(factory, 'running_pid', lambda _: None)
    monkeypatch.setattr(dashboard, 'pin_path', lambda: tmp_path / 'config' / 'approver-pin.json')

    srv = dashboard.DashboardServer(tmp_path, 0, token='tok', agents=list)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = request(srv, 'GET', '/api/state')
        assert status == 200
        data = json.loads(body)
        assert 'stalls' in data
        assert len(data['stalls']) == 1
        assert data['stalls'][0]['slug'] == project.name
        assert data['stalls'][0]['kind'] == 'dung_yen'

        # HTML includes the stall strip container and renderer.
        html_status, html = request(srv, 'GET', '/')
        assert html_status == 200
        assert 'id="stall-strip"' in html
        assert 'renderStalls(' in html

        # Watcher failure must never break /api/state.
        monkeypatch.setattr(stall_watch, 'stalls', lambda root: (_ for _ in ()).throw(RuntimeError('boom')))
        srv.invalidate_cache()
        err_status, err_body = request(srv, 'GET', '/api/state')
        assert err_status == 200
        assert json.loads(err_body)['stalls'] == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_overview_payload_marks_completed_published_and_views(tmp_path, monkeypatch) -> None:
    """UX2.1: overview() exposes completion, confirmed platforms, and channel views."""
    active_root = tmp_path / 'active'
    active_dir = create_v2_project_fixture(active_root / 'projects', state='draft_ready')
    ov_active = dashboard.overview(active_root)
    active_row = next(p for p in ov_active['projects'] if p['slug'] == active_dir.name)
    assert active_row['is_completed'] is False
    assert active_row['is_published'] is False
    assert active_row['published_platforms'] == []
    assert active_row['views'] is None

    done_root = tmp_path / 'done'
    done_dir = create_v2_project_fixture(done_root / 'projects', state='draft_ready')
    manifest_path = done_dir / 'project.yaml'
    manifest_path.write_text(
        manifest_path.read_text(encoding='utf-8').replace('state: draft_ready', 'state: packaged', 1),
        encoding='utf-8',
    )
    pub_dir = done_root / 'topics' / 'channel-publications'
    pub_dir.mkdir(parents=True, exist_ok=True)
    (pub_dir / 'yt-done.json').write_text(
        json.dumps({'slug': done_dir.name, 'platform': 'youtube', 'status': 'posted'}),
        encoding='utf-8',
    )
    (pub_dir / 'tt-pending.json').write_text(
        json.dumps({'slug': done_dir.name, 'platform': 'tiktok', 'status': 'pending_verification'}),
        encoding='utf-8',
    )
    monkeypatch.setattr(
        dashboard.channel_analytics,
        'channel_overview_payload',
        lambda root: {
            'connected': True,
            'videos': [
                {
                    'slug': done_dir.name,
                    'title_used': 'Video xong',
                    'views': 3450,
                    'metrics_observed': ['views'],
                },
            ],
        },
    )

    ov_done = dashboard.overview(done_root)
    done_row = next(p for p in ov_done['projects'] if p['slug'] == done_dir.name)
    assert done_row['is_completed'] is True
    assert done_row['is_published'] is True
    assert done_row['published_platforms'] == ['youtube']
    assert done_row['views'] == 3450

