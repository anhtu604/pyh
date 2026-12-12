"""Private isolated SDK process. JSON stdin/stdout only; never invoke upstream CLI/store."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import os
import re
import sys
from pathlib import Path

STAGE_FAILURES = {
    'launch_browser': ('launch_failed', 'Could not start the local browser backend'),
    'restore_session': ('session_restore_failed', 'Could not restore or check the TikTok session'),
    'open_upload': ('open_upload_failed', 'Could not open the TikTok upload project'),
    'upload_file': ('upload_failed', 'Could not transfer the approved video'),
    'fill_caption': ('caption_failed', 'Could not prepare the approved caption'),
    'set_privacy': ('privacy_failed', 'Could not prepare the selected visibility'),
    'submit': ('submit_failed', 'Could not submit the TikTok post'),
    'confirm': ('confirmation_failed', 'Could not validate the TikTok acceptance response'),
}
FAILURE_MESSAGES = dict(STAGE_FAILURES.values()) | {
    'backend_unavailable': 'Install the browser backend and local Google Chrome first',
    'session_expired': 'TikTok session expired; reconnect',
    'invalid_request': 'Could not read the bridge request',
    'signing_failed': 'Could not sign the TikTok submission request',
    'publish_uncertain': 'TikTok submission response was inconclusive',
    'publish_rejected': 'TikTok rejected the submission',
}


def _failure(stage, code=None):
    code = code or STAGE_FAILURES[stage][0]
    return {'ok': False, 'code': code, 'stage': stage, 'message_safe': FAILURE_MESSAGES[code]}


# The pinned autotok Client.upload() owns these steps. Inspect only frame names
# on failure, without replaying SDK calls or reading exception text or frame data.
_SDK_STAGES = {
    ('autotok.uploader', '_transfer'): 'upload_file',
    ('autotok.captions', 'build_caption'): 'fill_caption',
    ('autotok.uploader', '_payload'): 'set_privacy',
    ('autotok.uploader', '_publish'): 'submit',
    ('autotok.signer', 'start'): 'launch_browser',
}
_SUBMIT_CODES = {
    'SigningError': 'signing_failed',
    'PublishUncertainError': 'publish_uncertain',
    'PublishError': 'publish_rejected',
}


def _sdk_failure(stage, error):
    trace = error.__traceback__
    if stage == 'open_upload':
        while trace is not None:
            frame = trace.tb_frame
            stage = _SDK_STAGES.get((frame.f_globals.get('__name__'), frame.f_code.co_name), stage)
            trace = trace.tb_next
    kind = type(error)
    code = _SUBMIT_CODES.get(kind.__name__) if stage == 'submit' and kind.__module__ == 'autotok.errors' else None
    failure = _failure(stage, code)
    # TikTok's numeric status_code is a public error code, not provider text (PYH-002 2026-12-12).
    remote = getattr(error, 'status_code', None) if code == 'publish_rejected' else None
    if type(remote) is int and -2**31 <= remote < 2**31:
        failure['remote_status_code'] = remote
    # Doctor 2026-12-12 (PYH-001 code 5): keep TikTok's status_msg, filtered, never the exception text.
    reason = _safe_status_msg(getattr(error, 'status_msg', None)) if code == 'publish_rejected' else None
    if reason:
        failure['remote_status_msg'] = reason
    return failure


def _safe_status_msg(value):
    if not isinstance(value, str):
        return None
    text = re.sub(r'https?://\S+|www\.\S+|\S+@\S+', ' ', value)
    text = re.sub(r'[A-Za-z0-9_\-=+/]{20,}', ' ', text)
    text = ' '.join(''.join(c for c in text if c.isprintable()).split())
    return text[:120] or None


def verified_uid(cookies):
    values = {str(c.get('value')) for c in cookies
              if c.get('name') == 'uid_tt' and c.get('domain', '').lstrip('.') in ('tiktok.com', 'www.tiktok.com')}
    value = next(iter(values), '')
    if len(values) != 1 or not re.fullmatch(r'(?:[0-9]{1,40}|[0-9a-fA-F]{32,128})', value):
        raise ValueError('Missing stable TikTok identity')
    if value.isdecimal() and len(value) <= 40:
        return value
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def execute(body):
    stage = 'launch_browser'
    try:
        from autotok.accounts import Account
        from autotok.auth import open_login_session
        from autotok.uploader import MAX_CAPTION_LENGTH, Client

        if os.environ.get('AUTOTOK_BROWSER') != 'local' or not Path(os.environ['AUTOTOK_BROWSER_PATH']).is_file():
            return _failure(stage, 'backend_unavailable')
        login = body['action'] == 'login'
        if login:
            cookies, agent = open_login_session(proxy=None, timeout=540)
            session = {'cookies': cookies, 'user_agent': agent}
        stage = 'restore_session'
        if not login:
            session = body['session']
        uid = verified_uid(session['cookies'])
        if not login and uid != body['account_id']:
            return _failure(stage)
        client = Client(Account('healthvideo', **session), proxy=False)
        if client.check_session() is not True:
            return _failure(stage, 'session_expired')
        if login:
            return {'ok': True, 'uid': uid, 'session': session}

        stage = 'upload_file'
        path = Path(body['path'])
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != body['sha256']:
                return _failure(stage)
        stage = 'fill_caption'
        caption = body['caption']
        if not isinstance(caption, str) or not caption.strip() or len(caption) > MAX_CAPTION_LENGTH:
            return _failure(stage)
        stage = 'set_privacy'
        if body['privacy'] not in ('private', 'public'):
            return _failure(stage)
        stage = 'open_upload'
        result = client.upload(path, caption, visibility=body['privacy'],
                               allow_comment=False, allow_duet=False, allow_stitch=False)
        stage = 'confirm'
        storage_id, creation_id = str(result.video_id), str(result.creation_id)
        if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value) for value in (storage_id, creation_id)):
            return _failure(stage)
        # Storage ID and status_code=0 are acceptance, never independent publication proof.
        return {'ok': True, 'status': 'pending_verification',
                'storage_video_id': storage_id, 'creation_id': creation_id}
    except BaseException as error:  # noqa: BLE001 - SDK errors may contain secrets
        return _sdk_failure(stage, error)


def main():
    logging.disable(logging.CRITICAL)
    try:
        body = json.loads(sys.stdin.read(2_000_000))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = execute(body)
    except BaseException:  # noqa: BLE001 - SDK errors may contain secrets
        result = _failure('launch_browser', 'invalid_request')
    sys.stdout.write(json.dumps(result))


if __name__ == '__main__':
    main()
