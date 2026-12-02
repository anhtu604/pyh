import io
import json
import subprocess
import urllib.error
import wave

import pytest

from healthvideo.tts.base import TTSRequest, provider_identity
from healthvideo.tts.vibi import VibiError, VibiTTS, VoiceProfile, load_voice_profile
from healthvideo.workflows import factory_deps
from healthvideo.workflows.doctor import _vibi_check

PROFILE = VoiceProfile.model_validate({
    "provider": "vibi_minimax", "model_id": "speech-2.8-hd", "voice_id": "clone-1",
    "settings": {"speed": 1.0, "pitch": 0, "vol": 1.0}})


def _decode(argv, **kwargs):
    with wave.open(argv[-1], "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(48000)
        audio.writeframes(b"\x01\x00" * 4800)
    return subprocess.CompletedProcess(argv, 0)


def _opener(statuses, audio_url="https://api.vibi.pro/audio/t1.mp3", fail_first=None):
    calls = []

    def opener(request, *, timeout):
        calls.append(request)
        if fail_first and len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, fail_first, "busy", {}, None)
        if request.get_method() == "POST":
            return io.BytesIO(b'{"id": "t1"}')
        if "/v1/history/" in request.full_url:
            status = statuses.pop(0)
            return io.BytesIO(json.dumps({"status": status, "result": {"audio_url": audio_url}}).encode())
        return io.BytesIO(b"mp3")
    return opener, calls


def _tts(opener):
    return VibiTTS(PROFILE, api_key="secret-key", opener=opener, runner=_decode, sleep=lambda s: None)


def test_submits_polls_and_downloads(tmp_path):
    opener, calls = _opener(["processing", "completed"])
    result = _tts(opener).synthesize(TTSRequest(text="[sarcastic] Gút  đau?", language="vi"), tmp_path / "l.wav")
    body = json.loads(calls[0].data)
    assert calls[0].full_url == "https://api.vibi.pro/v1/text-to-speech/clone-1"
    assert body == {"text": "Gút đau?", "model_id": "speech-2.8-hd", "provider": "minimax",
                    "language_code": "Vietnamese", "voice_settings": {"speed": 1.0, "pitch": 0, "vol": 1.0}}
    assert all(c.get_header("User-agent") and c.get_header("Xi-api-key") == "secret-key" for c in calls)
    assert calls[-1].full_url == "https://api.vibi.pro/audio/t1.mp3"
    assert result.provider == "vibi_minimax" and result.duration_ms == 100
    assert provider_identity(_tts(opener))["model_id"] == "speech-2.8-hd"


def test_failed_task_error_hides_key(tmp_path):
    opener, _ = _opener(["failed"])
    with pytest.raises(VibiError) as error:
        _tts(opener).synthesize(TTSRequest(text="Gút", language="vi"), tmp_path / "l.wav")
    assert "secret-key" not in str(error.value)


def test_retries_transient_error(tmp_path):
    opener, calls = _opener(["completed"], fail_first=429)
    _tts(opener).synthesize(TTSRequest(text="Gút", language="vi"), tmp_path / "l.wav")
    assert len(calls) == 4


def test_rejects_foreign_audio_host_and_unknown_tag(tmp_path):
    opener, calls = _opener(["completed"], audio_url="https://evil.example/a.mp3")
    with pytest.raises(VibiError, match="unexpected audio location"):
        _tts(opener).synthesize(TTSRequest(text="Gút", language="vi"), tmp_path / "l.wav")
    assert not any("evil" in c.full_url for c in calls)
    with pytest.raises(ValueError, match="unsupported audio tag"):
        _tts(opener).synthesize(TTSRequest(text="[shouts] Gút", language="vi"), tmp_path / "l.wav")
    with pytest.raises(ValueError, match="speed"):
        _tts(opener).synthesize(TTSRequest(text="Gút", language="vi", speed=2.5), tmp_path / "l.wav")


@pytest.mark.parametrize("mode", ["silent", "unreadable"])
def test_silent_or_unreadable_decoded_audio_is_retryable_vibi_error(tmp_path, mode):
    opener, _ = _opener(["completed"])

    def bad_decode(argv, **kwargs):
        out = argv[-1]
        if mode == "unreadable":
            with open(out, "wb") as stream:
                stream.write(b"not-a-wav")
        else:
            with wave.open(out, "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(48000)
                audio.writeframes(b"\x00\x00" * 4800)
        return subprocess.CompletedProcess(argv, 0)

    tts = VibiTTS(PROFILE, api_key="secret-key", opener=opener, runner=bad_decode, sleep=lambda s: None)
    output = tmp_path / "bad.wav"
    with pytest.raises(VibiError) as caught:
        tts.synthesize(TTSRequest(text="Gút", language="vi"), output)
    assert not isinstance(caught.value, ValueError)
    assert "secret-key" not in str(caught.value)
    assert not output.exists()


def test_repo_profile_is_the_cloned_voice():
    profile = load_voice_profile()
    assert profile.provider == "vibi_minimax" and profile.settings.vol == 1.0


def test_auto_selects_vibi_or_falls_back(monkeypatch):
    monkeypatch.setenv("VIBI_API_KEY", "key")
    assert provider_identity(factory_deps.build_tts_provider())["provider"] == "vibi_minimax"
    monkeypatch.delenv("VIBI_API_KEY")
    sentinel = object()
    monkeypatch.setattr(factory_deps, "_build_vieneu_tts", lambda **kwargs: sentinel)
    with pytest.warns(RuntimeWarning, match="using VieNeu"):
        assert factory_deps.build_tts_provider() is sentinel
    with pytest.raises(ValueError, match="VIBI_API_KEY"):
        factory_deps.build_tts_provider(tts="vibi")


def test_doctor_reports_credit(monkeypatch):
    monkeypatch.setenv("VIBI_API_KEY", "key")
    monkeypatch.setattr("healthvideo.tts.vibi.account", lambda **kwargs: {"credit_balance": 127368})
    assert _vibi_check().detected == "127368 credits remaining"


def test_identity_preserves_settings_hash_and_never_contains_credentials(tmp_path):
    import hashlib

    first = VibiTTS(PROFILE, api_key="secret-key")
    settings = json.dumps(PROFILE.settings.model_dump(), sort_keys=True)
    assert first.cache_identity() == {
        "provider": "vibi_minimax", "voice_id": "clone-1", "model_id": "speech-2.8-hd",
        "runtime_id": "rest-" + hashlib.sha256(settings.encode()).hexdigest()[:24],
    }
    second = VibiTTS(PROFILE.model_copy(update={
        "settings": PROFILE.settings.model_copy(update={"pitch": 1})}), api_key="another-key")
    assert first.cache_identity() != second.cache_identity()
    assert "secret-key" not in json.dumps(first.cache_identity())


def test_usage_meter_records_submitted_text_in_explicit_path(tmp_path):
    opener, _ = _opener(["completed", "completed"])
    usage = tmp_path / "meter/tts-usage.json"
    tts = VibiTTS(PROFILE, api_key="secret-key", opener=opener, runner=_decode,
                  sleep=lambda _: None, usage_path=usage)
    tts.synthesize(TTSRequest(text="[sarcastic] Gút", language="vi"), tmp_path / "one.wav")
    tts.synthesize(TTSRequest(text="Đau", language="vi"), tmp_path / "two.wav")
    data = json.loads(usage.read_text(encoding="utf-8"))
    assert data["characters"] == len("GútĐau")
    assert [request["characters"] for request in data["requests"]] == [3, 3]
    assert all(request["provider"] == "vibi_minimax" for request in data["requests"])
    assert "secret-key" not in usage.read_text(encoding="utf-8")


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_http_errors_redact_provider_response_and_key(status):
    from healthvideo.tts.vibi import vibi_request

    def opener(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, status, "secret-key", {},
                                     io.BytesIO(b"secret-key"))

    with pytest.raises(VibiError) as caught:
        vibi_request("/v1/auth/me", api_key="secret-key", opener=opener,
                     retries=0)
    assert str(status) in str(caught.value)
    assert "secret-key" not in str(caught.value)


def test_ffmpeg_decode_has_bounded_transient_timeout(tmp_path):
    from healthvideo.tts.vibi import FFMPEG_TIMEOUT_SECONDS
    from healthvideo.workflows import incidents

    opener, _ = _opener(['completed'])

    def timeout(argv, **kwargs):
        assert kwargs['timeout'] == FFMPEG_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    tts = VibiTTS(PROFILE, api_key='secret-key', opener=opener, runner=timeout)
    with pytest.raises(TimeoutError, match='ffmpeg') as caught:
        tts.synthesize(TTSRequest(text='Gút', language='vi'), tmp_path / 'voice.wav')
    failure = incidents.classify_exception(caught.value, revision='001', station='produce')
    assert failure.klass == 'transient'
    assert failure.code == 'tts.vibi.decode_timeout'
    assert 'secret-key' not in str(caught.value)


def test_http_400_extracts_sanitized_json_error_and_lists_voices():
    from healthvideo.tts.vibi import vibi_request, voices

    def opener_deleted(request, **kwargs):
        body = json.dumps({"error": "voice is not ready (status: deleted) secret-key"}).encode("utf-8")
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    with pytest.raises(VibiError) as caught:
        vibi_request("/v1/text-to-speech/old", api_key="secret-key", opener=opener_deleted, retries=0)
    assert "400" in str(caught.value)
    assert "voice is not ready (status: deleted)" in str(caught.value)
    assert "secret-key" not in str(caught.value)

    def opener_voices(request, **kwargs):
        assert request.full_url.endswith("/v1/minimax/voices")
        return io.BytesIO(json.dumps({
            "voices": [{"id": "v1", "voice_name": "Tú", "status": "done", "language_tag": "Vietnamese", "gender": "Male"}],
        }).encode("utf-8"))

    rows = voices(api_key="secret-key", opener=opener_voices)
    assert rows == [{"id": "v1", "voice_name": "Tú", "status": "done", "language_tag": "Vietnamese", "gender": "Male"}]
