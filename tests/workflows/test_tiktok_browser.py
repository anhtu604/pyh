import copy
import hashlib
import json
import subprocess
import sys
from types import FunctionType, SimpleNamespace

import pytest

from healthvideo.workflows import channel_connections as connections
from healthvideo.workflows import tiktok_browser as browser
from healthvideo.workflows import tiktok_browser_bridge as helper


@pytest.fixture
def memory(tmp_path, monkeypatch):
    data = {'tiktok': {'client_id': 'client', 'account_id': 'oauth-id',
                       'token': {'access_token': 'SECRET', 'expires_at': 99999999999,
                                 'scopes': ['video.publish']}}}
    store = SimpleNamespace(read=lambda: copy.deepcopy(data), write=lambda value: (data.clear(), data.update(value)))
    monkeypatch.setattr(connections, '_store', lambda root: store)
    monkeypatch.setattr(browser, '_JOBS', {})
    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(browser.threading, 'Thread', ImmediateThread)
    return tmp_path, data


def cookies(uid='123'):
    return [{'name': 'uid_tt', 'value': uid, 'domain': '.tiktok.com'},
            {'name': 'sessionid', 'value': 'SECRET', 'domain': '.tiktok.com'}]


def test_verified_uid_requires_real_cookie():
    assert helper.verified_uid(cookies()) == '123'
    opaque_identity = 'abc123ff' * 4
    assert len(helper.verified_uid(cookies(opaque_identity))) == 64
    assert helper.verified_uid(cookies(opaque_identity)) != opaque_identity
    for invalid in ([], [{'name': 'uid_tt', 'value': '123', 'domain': 'evil.com'}], cookies('alias')):
        with pytest.raises(ValueError):
            helper.verified_uid(invalid)


def test_failed_or_missing_uid_login_preserves_oauth(memory, monkeypatch):
    root, data = memory
    for response in ({'session': {'cookies': []}}, {'uid': '123', 'session': {'cookies': cookies('456')}}):
        monkeypatch.setattr(browser, 'bridge', lambda *a, response=response, **k: response)
        result = browser._start(root, 'login')
        assert result['status'] == 'failed'
        assert data['tiktok']['account_id'] == 'oauth-id'
        assert 'browser_session' not in data['tiktok']
        assert connections.connection_status(root)['tiktok']['connection_method'] == 'oauth'


def test_success_session_has_no_analytics_or_public_secrets(memory, monkeypatch):
    root, data = memory
    monkeypatch.setattr(browser, 'bridge', lambda *a, **k: {
        'ok': True, 'uid': '123', 'session': {'cookies': cookies(), 'user_agent': 'agent'}})
    assert browser._start(root, 'login')['status'] == 'connected'
    status = connections.connection_status(root)['tiktok']
    assert status['can_publish'] and not status['can_sync']
    assert status['account_id'] == '123' and status['identity_source'] == 'session_cookie'
    assert 'SECRET' not in json.dumps(status)
    with pytest.raises(connections.ConnectionError, match='analytics'):
        connections.access_token(root, 'tiktok')
    assert connections.authorized_account(root, 'tiktok', ('video.publish',))['session']['cookies']
    browser.disconnect(root)
    assert 'browser_session' not in data['tiktok']
    assert connections.connection_status(root)['tiktok']['account_id'] == 'oauth-id'


def test_bridge_credentials_stdin_only(tmp_path, monkeypatch):
    python = tmp_path / 'python.exe'
    python.touch()
    monkeypatch.setattr(browser, '_python', lambda: python)
    monkeypatch.setattr(browser, '_chrome', lambda: python)
    def run(argv, **kwargs):
        assert 'SECRET' not in str(argv) + str(kwargs.get('env'))
        assert json.loads(kwargs['input'])['session'] == 'SECRET'
        assert kwargs['env']['AUTOTOK_BROWSER'] == 'local'
        return subprocess.CompletedProcess(argv, 0, b'{"ok":true}', b'')
    monkeypatch.setattr(browser, 'run_bounded', run)
    browser.bridge(tmp_path, {'action': 'upload', 'session': 'SECRET'})
    assert 'returncode=0' in next(tmp_path.glob('cache/logs/tiktok/*-upload.log')).read_text()


@pytest.mark.parametrize('timeout', [False, True])
def test_bridge_logs_redacted_stderr_on_exit_or_timeout(tmp_path, monkeypatch, timeout):
    python = tmp_path / 'python.exe'
    python.touch()
    monkeypatch.setattr(browser, '_python', lambda: python)
    monkeypatch.setattr(browser, '_chrome', lambda: python)
    stderr = ('cũ\n' * 4000 + 'Cookie: preference=fake-cookie\n'
              'stderr tail: test-only-echo\n').encode()

    def fail(argv, **kwargs):
        assert kwargs['stderr'] == subprocess.PIPE
        if timeout:
            raise subprocess.TimeoutExpired(argv, 600, output=b'fake-output', stderr=stderr)
        return subprocess.CompletedProcess(argv, 7, b'fake-output', stderr)

    monkeypatch.setattr(browser, 'run_bounded', fail)
    with pytest.raises(ValueError) as error:
        browser.bridge(tmp_path, {'action': 'upload', 'session': {'cookies': [{'value': 'test-only-echo'}]}})
    assert 'test-only-echo' not in str(error.value)
    log = next(tmp_path.glob('cache/logs/tiktok/*-upload.log')).read_text(encoding='utf-8')
    assert 'action=upload' in log and 'duration_ms=' in log
    assert ('timeout=true' if timeout else 'returncode=7') in log
    tail = log.split('stderr_tail:\n', 1)[1]
    assert len(tail.encode()) <= 8192
    assert 'stderr tail:' in tail
    for secret in ('fake-cookie', 'test-only-echo', 'fake-output'):
        assert secret not in log


def test_redacts_credential_formats_and_shortens_profile_paths():
    stderr = (r'Chrome at C:\Users\Test User\AppData\Local\Chrome' + '\n'
              'Cookie: custom=fake-cookie; another=fake-other\n'
              'cookie=custom=fake-cookie-value; another=fake-other-value\n'
              '"Authorization": Bearer fake-auth\n'
              "{'sessionid_ss': 'fake-session', 'sid_guard': 'fake-sid', 'ttwid': 'fake-ttwid'}\n"
              'msToken=fake-ms X-Bogus="fake-signature"\n'
              'https://example.invalid/path?%74oken=fake-query&other=fake-param\n'
              'GET /api?upload_id=fake-upload HTTP/1.1\n'
              'echo fake+body/abcdefghijklmnopqrstuvwxyzABCDE\\\"tail\n'
              f"blob={'Ab-_+/5z' * 4} digest={'a0' * 16} padded={'zX' * 15}==\n"
              '{"session": {\n "unlabelled": "fake-stdin-value"\n}}')
    safe = browser._redact_stderr(stderr.encode(), {'authorization': 'fake+body/abcdefghijklmnopqrstuvwxyzABCDE"tail'})
    assert r'~\AppData\Local\Chrome' in safe
    assert 'https://example.invalid/path' in safe
    assert 'fake-' not in safe and 'Test User' not in safe
    assert 'fake+' not in safe and '"tail' not in safe
    assert 'Ab-_+/5z' not in safe and 'a0' * 16 not in safe and 'zX' * 15 not in safe


@pytest.mark.parametrize(('step', 'module', 'function'), [
    ('launch_browser', 'autotok.signer', 'start'),
    ('restore_session', None, 'check_session'),
    ('open_upload', None, 'upload'),
    ('upload_file', 'autotok.uploader', '_transfer'),
    ('fill_caption', 'autotok.captions', 'build_caption'),
    ('set_privacy', 'autotok.uploader', '_payload'),
    ('submit', 'autotok.uploader', '_publish'),
    ('confirm', None, None),
])
def test_bridge_execute_reports_sdk_failure_stage(tmp_path, monkeypatch, step, module, function):
    def fail(*args, **kwargs):
        raise RuntimeError('fake-exception-secret')

    def upload(*args, **kwargs):
        return SimpleNamespace(video_id='invalid acceptance id', creation_id='id')

    if module:
        # Reproduce the pinned SDK traceback frame without installing or running the SDK.
        upload = FunctionType(fail.__code__.replace(co_name=function), {'__name__': module})
    elif function == 'upload':
        upload = fail
    client = SimpleNamespace(upload=upload, check_session=fail if function == 'check_session' else lambda: True)
    monkeypatch.setitem(sys.modules, 'autotok.accounts', SimpleNamespace(Account=lambda *a, **k: object()))
    monkeypatch.setitem(sys.modules, 'autotok.auth', SimpleNamespace(open_login_session=fail))
    monkeypatch.setitem(sys.modules, 'autotok.uploader', SimpleNamespace(Client=lambda *a, **k: client,
                                                                         MAX_CAPTION_LENGTH=2200))
    video = tmp_path / 'approved.mp4'
    video.write_bytes(b'approved')
    monkeypatch.setenv('AUTOTOK_BROWSER', 'local')
    monkeypatch.setenv('AUTOTOK_BROWSER_PATH', str(video))
    reply = helper.execute({'action': 'upload', 'account_id': '123', 'session': {'cookies': cookies()},
                            'path': str(video), 'sha256': hashlib.sha256(b'approved').hexdigest(),
                            'privacy': 'private', 'caption': 'caption'})
    assert reply == {'ok': False, 'code': helper.STAGE_FAILURES[step][0], 'stage': step,
                     'message_safe': helper.STAGE_FAILURES[step][1]}


def test_root_scoped_session_store(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'outside'))
    one = connections.SecretStore(tmp_path / 'project-one').path
    two = connections.SecretStore(tmp_path / 'project-two').path
    assert one != two and one.is_relative_to(tmp_path / 'outside')


def test_helper_never_persists_upstream_account_store():
    source = helper.Path(helper.__file__).read_text(encoding='utf-8')
    assert 'AccountStore' not in source
    assert 'login_interactive' not in source


def test_publish_rejection_keeps_tiktok_numeric_code_only(tmp_path, monkeypatch):
    # PYH-002 2026-12-12: CL01 attempt 3 ended "publish_rejected" with no reason anywhere.
    rejection = type('PublishError', (Exception,), {'__module__': 'autotok.errors'})

    def publish(*args, **kwargs):
        error = globals()['rejection']('fake-provider-text secret')
        error.status_code, error.status_msg = 10224, (
            'Content restricted https://t.example/x ABCDEFGHIJKLMNOPQRSTUVWX\x07')
        raise error

    upload = FunctionType(publish.__code__.replace(co_name='_publish'), {'__name__': 'autotok.uploader',
                                                                         'rejection': rejection})
    client = SimpleNamespace(upload=upload, check_session=lambda: True)
    monkeypatch.setitem(sys.modules, 'autotok.accounts', SimpleNamespace(Account=lambda *a, **k: object()))
    monkeypatch.setitem(sys.modules, 'autotok.auth', SimpleNamespace(open_login_session=None))
    monkeypatch.setitem(sys.modules, 'autotok.uploader', SimpleNamespace(Client=lambda *a, **k: client,
                                                                         MAX_CAPTION_LENGTH=2200))
    video = tmp_path / 'approved.mp4'
    video.write_bytes(b'approved')
    monkeypatch.setenv('AUTOTOK_BROWSER', 'local')
    monkeypatch.setenv('AUTOTOK_BROWSER_PATH', str(video))
    reply = helper.execute({'action': 'upload', 'account_id': '123', 'session': {'cookies': cookies()},
                            'path': str(video), 'sha256': hashlib.sha256(b'approved').hexdigest(),
                            'privacy': 'private', 'caption': 'caption'})
    assert reply == {'ok': False, 'code': 'publish_rejected', 'stage': 'submit',
                     'message_safe': 'TikTok rejected the submission', 'remote_status_code': 10224,
                     'remote_status_msg': 'Content restricted'}
    # Doctor 2026-12-12 (PYH-001): the filtered status_msg is kept; exception text never is.
    assert 'secret' not in json.dumps(reply)


def test_bridge_carries_rejection_code_to_failure_and_log(tmp_path, monkeypatch):
    # PYH-002 2026-12-12: the log said only "TikTok rejected the submission".
    python = tmp_path / 'python.exe'
    python.touch()
    monkeypatch.setattr(browser, '_python', lambda: python)
    monkeypatch.setattr(browser, '_chrome', lambda: python)
    reply = {'ok': False, 'code': 'publish_rejected', 'stage': 'submit', 'remote_status_code': 10224,
             'remote_status_msg': 'Content restricted'}
    monkeypatch.setattr(browser, 'run_bounded', lambda argv, **kwargs: subprocess.CompletedProcess(
        argv, 0, json.dumps(reply).encode(), b''))
    with pytest.raises(browser.BrowserFailure) as error:
        browser.bridge(tmp_path, {'action': 'upload', 'session': 'SECRET'})
    assert (error.value.code, error.value.remote_status_code) == ('publish_rejected', 10224)
    log = next(tmp_path.glob('cache/logs/tiktok/*-upload.log')).read_text()
    assert 'remote_status_code=10224' in log and 'remote_status_msg=Content restricted' in log
    assert error.value.remote_status_msg == 'Content restricted'
