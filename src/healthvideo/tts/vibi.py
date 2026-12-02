"""vibi.pro MiniMax adapter for the doctor's cloned voice. Credentials never enter identities or errors."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from healthvideo.storage.files import read_yaml
from healthvideo.tts.audio_checks import inspect_wav
from healthvideo.tts.base import TTSRequest, TTSResult
from healthvideo.tts.voicestudio import VoiceStudioSettings
from healthvideo.workflows.incidents import Incident, IncidentError, Target

FFMPEG_TIMEOUT_SECONDS = 120

API_ROOT = "https://api.vibi.pro"
# Cloudflare rejects requests without a User-Agent (error 1010).
USER_AGENT = "healthvideo/1.0"


VOICE_PROFILE_PATH = Path(__file__).resolve().parents[3] / "profiles" / "voice.yaml"


class MiniMaxSettings(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pitch: int = Field(default=0, ge=-12, le=12)
    vol: float = Field(default=1.0, ge=0.01, le=10)


class VoiceProfile(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["vibi_minimax"] = "vibi_minimax"
    model_id: str | None = None
    voice_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    settings: MiniMaxSettings = Field(default_factory=MiniMaxSettings)
    voicestudio: VoiceStudioSettings | None = None
    allowed_tags: tuple[str, ...] = (
        "sarcastic", "curious", "excited", "chuckles", "sighs", "whispers", "pause",
    )


def load_voice_profile(path: Path = VOICE_PROFILE_PATH) -> VoiceProfile:
    return VoiceProfile.model_validate(read_yaml(path))


class VibiError(RuntimeError):
    """A deliberately sanitized provider error."""


class VibiIncidentError(IncidentError, VibiError):
    pass


class VibiDecodeTimeout(IncidentError, TimeoutError):
    pass


def _transient_vibi_error(code: str, message: str) -> VibiIncidentError:
    return VibiIncidentError(Incident(
        "", "produce", code, Target(file="profiles/voice.yaml", field="provider"),
        "", "transient", message,
    ))


def _sanitize_error_detail(body: bytes, *, api_key: str) -> str:
    """Extract a short, credential-free error message from a JSON HTTPError body."""
    if not body:
        return ""
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    raw_detail: object = None
    for key in ("error", "detail_error", "detail", "message"):
        val = parsed.get(key)
        if isinstance(val, dict):
            val = val.get("message") or val.get("error") or val.get("detail")
        if isinstance(val, str) and val.strip():
            raw_detail = val
            break
    if not isinstance(raw_detail, str):
        return ""
    cleaned = " ".join(raw_detail.split())
    if api_key.strip():
        cleaned = cleaned.replace(api_key.strip(), "[redacted]")
    cleaned = re.sub(r"(?i)(?:xi-api-key|bearer)\s*[:=]?\s*\S+", "[redacted]", cleaned)
    return cleaned[:200].rstrip()


def vibi_request(
    url: str, *, api_key: str, payload: dict[str, Any] | None = None,
    opener=None, timeout: float = 60, retries: int = 3, sleep=time.sleep,
) -> bytes:
    """Retry only transient HTTP responses; never echo transport exception contents."""
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        url if url.startswith("http") else API_ROOT + url,
        data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(),
        headers={"xi-api-key": api_key, "User-Agent": USER_AGENT, "Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    unauthorized = 0
    attempt = 0
    while True:
        try:
            with opener(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            try:
                body = error.read(4096)
            except OSError:
                body = b""
            error.close()
            if (status == 429 or 500 <= status < 600) and attempt < retries:
                sleep(min(2**attempt, 8))
                attempt += 1
                continue
            # vibi intermittently answers 401 for a valid key (seen 2026-11-20): retry it
            # on its own budget, only when retries are enabled.
            if status == 401 and retries > 0 and unauthorized < 10:
                unauthorized += 1
                sleep(1)
                continue
            detail = _sanitize_error_detail(body, api_key=api_key)
            message = f"vibi HTTP {status}" + (f": {detail}" if detail else "")
            message += "; check credit, voice and API key."
            if status == 429 or 500 <= status < 600:
                raise _transient_vibi_error("tts.vibi.http_transient", message) from None
            raise VibiError(message) from None
        except (OSError, ValueError):
            raise _transient_vibi_error(
                "tts.vibi.connection", "vibi connection failed; check network and API configuration.",
            ) from None


def account(*, api_key: str, opener=None) -> dict[str, Any]:
    try:
        return json.loads(vibi_request("/v1/auth/me", api_key=api_key, opener=opener))
    except (ValueError, TypeError):
        raise VibiError("vibi returned invalid account information.") from None


def voices(*, api_key: str, opener=None) -> list[dict[str, Any]]:
    """Return available MiniMax voices on the vibi account without exposing credentials."""
    try:
        payload = json.loads(vibi_request("/v1/minimax/voices", api_key=api_key, opener=opener))
    except (ValueError, TypeError):
        raise VibiError("vibi returned invalid voices information.") from None
    rows = payload.get("voices") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise VibiError("vibi returned invalid voices information.") from None
    return [
        {
            "id": str(row.get("id") or ""),
            "voice_name": str(row.get("voice_name") or ""),
            "status": str(row.get("status") or ""),
            "language_tag": str(row.get("language_tag") or ""),
            "gender": str(row.get("gender") or ""),
        }
        for row in rows
        if isinstance(row, dict)
    ]


class VibiTTS:
    """Async task: submit, poll history until completed, download the mp3."""

    provider_name = "vibi_minimax"
    require_signal = True

    def __init__(
        self, profile: VoiceProfile, *, api_key: str | None = None, opener=None,
        runner=subprocess.run, timeout: float = 60, retries: int = 3,
        sleep=time.sleep, usage_path: Path | None = None, poll_seconds: float = 2,
        max_wait_seconds: float = 180,
    ) -> None:
        self.profile = profile
        self.model_id = profile.model_id or "speech-2.8-hd"
        self._api_key = api_key if api_key is not None else os.environ.get("VIBI_API_KEY", "")
        if not self._api_key.strip():
            raise VibiError("Set VIBI_API_KEY in the local .env file.")
        self.opener, self.runner = opener, runner
        self.timeout, self.retries, self.sleep = timeout, retries, sleep
        self.usage_path = usage_path
        self.poll_seconds, self.max_wait_seconds = poll_seconds, max_wait_seconds

    def cache_identity(self) -> dict[str, str]:
        settings = json.dumps(self.profile.settings.model_dump(), sort_keys=True)
        return {"provider": self.provider_name, "model_id": self.model_id,
                "voice_id": self.profile.voice_id,
                "runtime_id": "rest-" + hashlib.sha256(settings.encode()).hexdigest()[:24]}

    def set_usage_path(self, path: Path) -> None:
        self.usage_path = path

    def _record_usage(self, text: str, output: Path) -> None:
        parent = output.parent
        if parent.name.startswith(".loudnorm-"):
            parent = parent.parent
        path = self.usage_path or parent / "tts-usage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
            "provider": self.provider_name, "characters": 0, "requests": [],
            "count_basis": "submitted Unicode characters; consult subscription for billed credits",
        }
        data["characters"] += len(text)
        data["requests"].append({"characters": len(text), **self.cache_identity(),
                                 "text_sha256": hashlib.sha256(text.encode()).hexdigest()})
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)

    def _call(self, url: str, payload: dict[str, Any] | None = None) -> bytes:
        return vibi_request(url, api_key=self._api_key, payload=payload, opener=self.opener,
                            timeout=self.timeout, retries=self.retries, sleep=self.sleep)

    def _json(self, url: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return json.loads(self._call(url, payload))
        except (ValueError, TypeError):
            raise VibiError("vibi returned an invalid response.") from None

    def synthesize(self, request: TTSRequest, output: Path) -> TTSResult:
        settings = self.profile.settings.model_dump()
        settings["speed"] = settings["speed"] * request.speed
        if not 0.5 <= settings["speed"] <= 2.0:
            raise ValueError("MiniMax combined speed must be between 0.5 and 2.0")
        tags = re.findall(r"\[([^\[\]]+)\]", request.text)
        if any(tag not in self.profile.allowed_tags for tag in tags):
            raise ValueError("Delivery contains an unsupported audio tag")
        # MiniMax would read delivery tags aloud, so delivery tags are dropped.
        text = re.sub(r"\s+", " ", re.sub(r"\[[^\[\]]+\]", " ", request.text)).strip()
        task = self._json(f"/v1/text-to-speech/{self.profile.voice_id}", {
            "text": text, "model_id": self.model_id, "provider": "minimax",
            "language_code": "Vietnamese", "voice_settings": settings})
        waited = 0.0
        while True:
            info = self._json(f"/v1/history/{task.get('id')}")
            if info.get("status") == "completed":
                break
            if info.get("status") == "failed":
                raise VibiError("vibi synthesis failed; check the voice and text.")
            if waited >= self.max_wait_seconds:
                raise _transient_vibi_error("tts.vibi.timeout", "vibi synthesis timed out.")
            self.sleep(self.poll_seconds)
            waited += self.poll_seconds
        audio_url = (info.get("result") or {}).get("audio_url")
        # The API key is sent with the download, so only vibi's own host is accepted.
        if not isinstance(audio_url, str) or not audio_url.startswith(API_ROOT + "/"):
            raise VibiError("vibi returned an unexpected audio location.")
        audio = self._call(audio_url)
        self._record_usage(text, output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".vibi-", dir=output.parent) as temporary:
            source = Path(temporary) / "speech.mp3"
            source.write_bytes(audio)
            try:
                result = self.runner(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                     "-i", str(source), "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(output)],
                    capture_output=True, check=False, timeout=FFMPEG_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                raise VibiDecodeTimeout(_transient_vibi_error(
                    "tts.vibi.decode_timeout", f"ffmpeg decode timed out after {FFMPEG_TIMEOUT_SECONDS}s",
                ).incident) from None
            except OSError:
                raise VibiError("ffmpeg is required to decode vibi audio.") from None
            if result.returncode:
                raise VibiError("ffmpeg could not decode vibi audio.")
        try:
            report = inspect_wav(output, require_signal=self.require_signal)
        except ValueError as error:
            output.unlink(missing_ok=True)
            raise VibiError(f"vibi returned invalid audio: {error}") from None
        return TTSResult(provider=self.provider_name, audio_file=output, duration_ms=report.duration_ms)
