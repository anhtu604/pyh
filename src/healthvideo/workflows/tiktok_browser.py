"""Optional local-browser backend with encrypted sessions and bounded isolated jobs."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, quote_plus
from uuid import uuid4

from healthvideo.process import is_same_process, run_bounded, terminate_process_tree
from healthvideo.workflows.tiktok_browser_bridge import FAILURE_MESSAGES, STAGE_FAILURES

SHA = '0bcbbdcff3600fbc09a47b9be107d1d3fd49b260'
SOURCE = 'autotok @ git+https://github.com/makiisthenes/TiktokAutoUploader.git@' + SHA
_LOCK = threading.RLock()
_JOBS = {}
_STDOUT_LIMIT = 2_000_000
_STDERR_TAIL_LIMIT = 8192
_REDACTED = '[redacted]'
_BRIDGE_ERRORS = FAILURE_MESSAGES | {
    'bridge_failed': 'TikTok browser operation failed; check profile before retrying',
    'bridge_interrupted': 'TikTok browser operation interrupted; check profile before retrying',
    'process_exit': 'TikTok browser bridge exited unsuccessfully',
    'timeout': 'TikTok browser bridge timed out',
    'stdout_too_large': 'TikTok browser bridge output exceeded the size limit',
    'invalid_response': 'TikTok browser bridge returned an invalid response',
}
_SECRET_FIELD = (r'(?<![\w-])["\']?(?:set-cookie|cookies?|authorization|session(?:id[\w-]*)?|'
                 r'sid_[\w-]*|msToken|ttwid|X-Bogus|[\w-]*token)["\']?')
_SECRET_PATTERNS = (
    rf'(?is:{_SECRET_FIELD}\s*[:=]\s*[\[{{].*)',
    (r'''(?i:(?<![\w-])["']?(?:set-cookie|cookie|authorization)["']?[ \t]*[:=][ \t]*[^\r\n]*'''
     r'(?:\r?\n[ \t]+[^\r\n]+)*)'),
    rf'''(?ix:{_SECRET_FIELD}\s*[:=]\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;&}}\]]+))''',
)
_URL_QUERY = re.compile(r'''(https?://[^\s"'<>?#]+)\?[^\s"'<>#]*|\?[^\s"'<>?#]*=[^\s"'<>#]*''', re.IGNORECASE)
_USER_HOME = re.compile(r'''(?i)(?:[a-z]:[\\/]+users|/(?:home|users))[\\/]+[^\\/\r\n"'<>:;]+''')
_BASE64_CHAR = r'[A-Za-z0-9_+/-]'
_LONG_VALUE = re.compile(rf'{_BASE64_CHAR}{{32,}}={{0,2}}|{_BASE64_CHAR}{{31}}={{1,2}}|{_BASE64_CHAR}{{30}}==')


class BrowserFailure(ValueError):
    def __init__(self, code, stage=None):
        super().__init__(_BRIDGE_ERRORS[code])
        self.code = code
        self.stage = stage
        self.log_path = None
        self.remote_status_code = None
        self.remote_status_msg = None


class SessionExpired(BrowserFailure):
    """Safe session failure; no provider details."""


def _credential_values(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from _credential_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _credential_values(child)
    elif isinstance(value, str) and value:
        yield value


def _redact_stderr(stderr, body):
    text = (stderr or b'').decode('utf-8', errors='replace')
    # Catch short, unlabeled echoes of stdin credentials, including URL and JSON forms.
    echoes = {form for key in ('session', 'authorization') for value in _credential_values(body.get(key))
              for form in (value, json.dumps(value)[1:-1], quote(value, safe=''), quote_plus(value))}
    secrets = '|'.join((*_SECRET_PATTERNS, *(re.escape(value) for value in sorted(echoes, key=len, reverse=True))))
    text = re.sub(secrets, _REDACTED, text)
    text = _URL_QUERY.sub(r'\1?' + _REDACTED, text)
    text = _USER_HOME.sub('~', text)
    text = _LONG_VALUE.sub(_REDACTED, text)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    return text.encode('utf-8')[-_STDERR_TAIL_LIMIT:].decode('utf-8', errors='ignore')


def _write_log(root, body, started_at, duration_ms, returncode, failure, bridge_code, stderr):
    action = body.get('action')
    if action not in ('login', 'upload'):
        action = 'unknown'
    stamp = started_at.strftime('%Y%m%dT%H%M%S.%fZ')
    relative = Path('cache/logs/tiktok') / f'{stamp}-{uuid4().hex[:8]}-{action}.log'
    path = Path(root) / relative
    code = failure.code if failure else None
    stage = failure.stage if failure else None
    header = (f'action={action}\nduration_ms={duration_ms}\nreturncode={returncode}\n'
              f'timeout={str(code == "timeout").lower()}\ncode={code}\nstage={stage}\n'
              f'bridge_code={bridge_code}\nremote_status_code={getattr(failure, "remote_status_code", None)}\nremote_status_msg={getattr(failure, "remote_status_msg", None)}\nmessage_safe={str(failure) if failure else ""}\nstderr_tail:\n')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8', newline='\n') as log:
            log.write(header + _redact_stderr(stderr, body))
    except OSError:
        return None  # A diagnostic write cannot change the publication outcome.
    return relative.as_posix()


def _environment():
    allowed = {'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'TEMP', 'TMP', 'LOCALAPPDATA',
               'APPDATA', 'USERPROFILE', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMSPEC',
               'HOMEDRIVE', 'HOMEPATH', 'LANG', 'LC_ALL'}
    return {k: v for k, v in os.environ.items() if k.upper() in allowed}


def backend_path():
    return Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local/share')) / 'HealthVideo/tools/autotok'


def _python():
    return backend_path() / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def _chrome():
    candidates = [Path(os.environ.get(key, 'C:/missing')) / 'Google/Chrome/Application/chrome.exe'
                  for key in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')]
    return next((p for p in candidates if p.is_file()), None)


def _run(argv, *, body=None, timeout=600, cancel=None, env=None):
    def spawned(pid, token):
        if cancel is not None:
            with _LOCK:
                cancel.update(pid=pid, token=token)
                if cancel.get('cancelled') and is_same_process(pid, token):
                    terminate_process_tree(pid)
    result = run_bounded([str(v) for v in argv],
                         input=None if body is None else json.dumps(body).encode(),
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL if body is None else subprocess.PIPE,
                         timeout=timeout, on_spawn=spawned, env=env or _environment())
    if body is None and (result.returncode or len(result.stdout) > _STDOUT_LIMIT):
        raise BrowserFailure('bridge_interrupted')
    return result


def _read_response(raw):
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return result if isinstance(result, dict) else None


def bridge(root, body, *, cancel=None):
    started_at, start = datetime.now(UTC), time.monotonic()
    failure = returncode = bridge_code = None
    stderr = b''
    try:
        chrome, python = _chrome(), _python()
        if not python.is_file() or not chrome:
            raise BrowserFailure('backend_unavailable', 'launch_browser')
        # Credentials are passed only on stdin, never command arguments or environment.
        env = _environment()
        env.update(AUTOTOK_BROWSER='local', AUTOTOK_BROWSER_PATH=str(chrome))
        process = _run([python, '-I', Path(__file__).with_name('tiktok_browser_bridge.py')],
                       body=body, timeout=600, cancel=cancel, env=env)
        returncode, stderr = process.returncode, process.stderr
        oversized = len(process.stdout) > _STDOUT_LIMIT
        response = None if oversized else _read_response(process.stdout)
        stage = None
        if response is not None:
            candidate = response.get('stage')
            if isinstance(candidate, str) and candidate in STAGE_FAILURES:
                stage = candidate
            candidate = response.get('code')
            if isinstance(candidate, str) and candidate in FAILURE_MESSAGES:
                bridge_code = candidate
        if returncode:
            raise BrowserFailure('process_exit', stage)
        if oversized:
            raise BrowserFailure('stdout_too_large')
        if response is None:
            raise BrowserFailure('invalid_response')
        if bridge_code == 'session_expired':
            raise SessionExpired(bridge_code, 'restore_session')
        if response.get('ok') is not True:
            code = bridge_code or (STAGE_FAILURES[stage][0] if stage else 'bridge_failed')
            rejected = BrowserFailure(code, stage)
            remote = response.get('remote_status_code')
            if bridge_code == 'publish_rejected' and type(remote) is int and -2**31 <= remote < 2**31:
                rejected.remote_status_code = remote
            reason = response.get('remote_status_msg')
            if bridge_code == 'publish_rejected' and isinstance(reason, str) and reason.isprintable():
                rejected.remote_status_msg = reason[:120]
            raise rejected
        return response
    except subprocess.TimeoutExpired as error:
        stderr = error.stderr
        failure = BrowserFailure('timeout')
    except BrowserFailure as error:
        failure = error
    except BaseException:  # noqa: BLE001 - do not propagate process inputs or raw exceptions
        failure = BrowserFailure('bridge_interrupted')
    finally:
        duration_ms = round((time.monotonic() - start) * 1000)
        log_path = _write_log(root, body, started_at, duration_ms, returncode, failure, bridge_code, stderr)
    failure.log_path = log_path
    raise failure from None


def browser_status(root):
    from healthvideo.workflows import channel_connections as connections
    with _LOCK:
        job = _JOBS.get(str(Path(root).resolve()), {})
        connected = connections.connection_status(root)['tiktok'].get('connection_method') == 'browser_session'
        pin = backend_path() / 'pin.txt'
        return {'installed': _python().is_file() and pin.is_file() and pin.read_text(encoding='ascii') == SHA,
                'status': job.get('status', 'connected' if connected else 'idle'),
                'message': job.get('message', '')}


def _start(root, action):
    key = str(Path(root).resolve())
    with _LOCK:
        if _JOBS.get(key, {}).get('status') in ('installing', 'logging_in'):
            return browser_status(root)
        job = {'status': 'installing' if action == 'install' else 'logging_in', 'message': ''}
        _JOBS[key] = job

    def run():
        try:
            if action == 'install':
                (backend_path() / 'pin.txt').unlink(missing_ok=True)
                _run([sys.executable, '-m', 'venv', backend_path()], timeout=120, cancel=job)
                _run([_python(), '-m', 'pip', 'install', '--disable-pip-version-check', SOURCE], timeout=600, cancel=job)
                check = ("import importlib.metadata as m,json; import autotok.auth,autotok.uploader; "
                         "assert m.version('autotok')=='2.1.0'; "
                         "assert json.loads(m.distribution('autotok').read_text('direct_url.json'))"
                         "['vcs_info']['commit_id']=='" + SHA + "'")
                _run([_python(), '-I', '-c', check], timeout=30, cancel=job)
                (backend_path() / 'pin.txt').write_text(SHA, encoding='ascii')
                state = 'idle'
            else:
                result = bridge(root, {'action': 'login'}, cancel=job)
                from healthvideo.workflows import channel_connections as connections
                from healthvideo.workflows.tiktok_browser_bridge import verified_uid
                uid = verified_uid(result['session']['cookies'])
                if uid != result.get('uid'):
                    raise ValueError()
                with _LOCK, connections._LOCK:
                    if job.get('cancelled'):
                        return
                    store = connections._store(root)
                    data = store.read()
                    expiry = [float(c['expires']) for c in result['session']['cookies']
                              if c.get('name') in ('sessionid', 'sessionid_ss') and c.get('expires', -1) > 0]
                    data.setdefault('tiktok', {})['browser_session'] = {
                        'account_id': uid, 'session': result['session'], 'last_verified_at': time.time(),
                        'expires_at': min(expiry) if expiry else None}
                    store.write(data)
                state = 'connected'
            with _LOCK:
                if not job.get('cancelled'):
                    job['status'] = state
        except BaseException:  # noqa: BLE001 - SDK boundary never persists raw errors
            with _LOCK:
                if not job.get('cancelled'):
                    job.update(status='failed', message='TikTok browser operation failed; check Chrome or reconnect')

    threading.Thread(target=run, daemon=True).start()
    return browser_status(root)


def install_backend(root):
    return _start(root, 'install')


def begin_login(root):
    if not browser_status(root)['installed']:
        raise ValueError('Install the browser backend first')
    return _start(root, 'login')


def disconnect(root):
    from healthvideo.workflows import channel_connections as connections
    with _LOCK:
        job = _JOBS.pop(str(Path(root).resolve()), {})
        job['cancelled'] = True
        if job.get('pid') and is_same_process(job['pid'], job.get('token')):
            terminate_process_tree(job['pid'])
        with connections._LOCK:
            store = connections._store(root)
            data = store.read()
            data.get('tiktok', {}).pop('browser_session', None)
            store.write(data)
    return browser_status(root)


def invalidate_session(root, account_id):
    from healthvideo.workflows import channel_connections as connections
    with connections._LOCK:
        store = connections._store(root)
        data = store.read()
        session = data.get('tiktok', {}).get('browser_session', {})
        if session.get('account_id') == account_id:
            session['needs_reauth'] = True
            store.write(data)


def upload_snapshot(stream, *, root, sha256, caption, privacy, authorization):
    with TemporaryDirectory(prefix='healthvideo-approved-') as directory:
        path = Path(directory) / 'approved.mp4'
        with path.open('xb') as target:
            stream.seek(0)
            while chunk := stream.read(8 * 1024 * 1024):
                target.write(chunk)
        result = bridge(root, {'action': 'upload', 'path': str(path), 'sha256': sha256,
                               'caption': caption, 'privacy': privacy,
                               'account_id': authorization['account_id'], 'session': authorization['session']})
        return {k: result[k] for k in ('storage_video_id', 'creation_id') if k in result}
