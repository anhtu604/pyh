import re
import subprocess
from functools import wraps
from hashlib import sha256
from os import fsdecode
from pathlib import PureWindowsPath
from uuid import uuid4

import pytest

from healthvideo.domain.brand import MascotPose
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.workflows.factory import wake_background as write_wakeup_stamp
from tests.brand_artwork import png_bytes


@pytest.fixture(autouse=True)
def guard_real_processes(monkeypatch, request):
    """Stop agent and factory launches at the boundary, including captured Popen aliases."""
    from healthvideo.workflows import chat, factory

    def forbidden(operation):
        pytest.fail(f"Real process blocked in {request.node.nodeid}: {operation}. Inject a fake.")

    original = subprocess.Popen.__init__
    allow_media = request.node.get_closest_marker("real_process") is not None
    agent = re.compile(
        r"(?<![\w.-])(?:agy|codex|claude|omniroute)(?:\.(?:exe|cmd|bat|ps1))?(?![\w.-])", re.IGNORECASE,
    )
    worker = re.compile(
        r"(?:healthvideo\.workflows\.(?:repair_service|dashboard|telegram_bot)\b|(?:^|\s)xuong(?:\s|$)"
        r"|(?:^|\s)telegram\s+run(?:\s|$)|healthvideo\.cli import app; app\(\)[\"']?\s+app(?:\s|$))",
        re.IGNORECASE,
    )

    def guarded(self, args, *positional, **kwargs):
        executable = kwargs.get("executable") or (positional[1] if len(positional) > 1 else None)
        if isinstance(args, (list, tuple)):
            if not args:
                return original(self, args, *positional, **kwargs)
            command = [fsdecode(value) for value in args]
            exe = PureWindowsPath(fsdecode(executable or command[0])).stem.lower()
            payload = subprocess.list2cmdline(command[1:])
        else:
            command = fsdecode(args)
            match = re.match(r'\s*(?:"([^"]+)"|(\S+))', command)
            first = (match[1] or match[2]) if match else ""
            exe = PureWindowsPath(fsdecode(executable or first)).stem.lower()
            payload = command[match.end():] if match else ""
        shell = kwargs.get("shell") or exe in {"cmd", "powershell", "pwsh", "bash", "sh"}
        if (exe in {"agy", "codex", "claude", "omniroute"}
                or shell and agent.search(payload)
                or exe == "node" and re.search(r"[/\\]omniroute\.[cm]?js\b", payload, re.IGNORECASE)):
            forbidden(f"agent CLI ({exe})")
        if (exe == "healthvideo"
                or shell and re.search(r"\bhealthvideo(?:\.exe)?\b", payload, re.IGNORECASE)
                or exe.startswith("python") and re.search(r"(?:^|\s)-m\s+healthvideo(?:\.cli)?(?:\s|$)", payload)):
            forbidden("healthvideo CLI")
        if (shell or exe in {"python", "pythonw", "healthvideo"} or exe.startswith("python3")) and (
            worker.search(payload) or exe == "healthvideo" and re.match(r"app(?:\s|$)", payload)
        ):
            forbidden(f"factory worker ({exe})")
        remotion_cli = exe in {"node", "pnpm", "npm", "npx"} and re.search(
            r"(?:^|\s)remotion(?:\s|$)|[/\\]remotion(?:-cli)?\.[cm]?js\b|@remotion[/\\]cli", payload,
        )
        if not allow_media and (exe in {"ffmpeg", "ffprobe", "remotion"} or remotion_cli):
            pytest.fail(f"Real media process blocked in {request.node.nodeid}: {exe}. "
                        "Inject a fake or mark the test real_process.")
        return original(self, args, *positional, **kwargs)

    # hide_child_consoles can wrap __init__ and mark the wrapper on this same class.
    monkeypatch.setattr(subprocess.Popen, "_hides_console",
                        getattr(subprocess.Popen, "_hides_console", False), raising=False)
    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)
    monkeypatch.setattr(chat, "start", wraps(chat.start)(lambda *_: forbidden("chat.start")))
    monkeypatch.setattr(factory, "wake_background", lambda *_: forbidden("factory.wake_background"))


@pytest.fixture
def fake_coordinator(monkeypatch):
    """Capture queued coordinator work without starting the daemon thread."""
    from healthvideo.workflows import chat

    calls = []
    monkeypatch.setattr(chat, "start", lambda root, message_id: calls.append((root, message_id)))
    return calls


@pytest.fixture
def fake_factory_wake(monkeypatch):
    from healthvideo.workflows import factory

    calls = []
    monkeypatch.setattr(factory, "wake_background", calls.append)
    return calls


@pytest.fixture
def wakeup_stamp_only(monkeypatch):
    """Exercise the stamp contract with a temporary root and no running factory."""
    from healthvideo.workflows import factory

    monkeypatch.setattr(factory, "wake_background", write_wakeup_stamp)
    return write_wakeup_stamp


@pytest.fixture(autouse=True)
def synthetic_motion_decoder(monkeypatch, request):
    """Stub MP4s from synthetic renderers have no decodable frames."""
    from healthvideo.render import motion_report

    def no_frames(*_args, **_kwargs):
        raise RuntimeError("Synthetic video has no decodable frames")

    if request.node.get_closest_marker("real_process") is None:
        monkeypatch.setattr(motion_report, "measure_video", no_frames)


@pytest.fixture(scope='session')
def brand_profile_path(tmp_path_factory):
    from pathlib import Path

    data = read_yaml(Path('profiles/brand.vi.yaml'))
    data['mascot'].pop('artwork', None)
    path = tmp_path_factory.mktemp('brand-fixture') / 'brand.yaml'
    write_yaml_atomic(path, data)
    return path


@pytest.fixture(autouse=True)
def ignore_real_dotenv(monkeypatch):
    """CLI tests run from the repo root; never pull the operator's real .env (keys, local paths)."""
    from pathlib import Path

    from healthvideo import cli, env

    real = (Path(__file__).resolve().parents[1] / ".env").resolve()
    monkeypatch.setattr(
        cli, "load_dotenv", lambda path: {} if Path(path).resolve() == real else env.load_dotenv(path)
    )


@pytest.fixture(autouse=True)
def synthetic_workflow_brand(brand_profile_path, monkeypatch):
    from healthvideo.workflows import long_form, produce, visual_assets

    monkeypatch.setattr(visual_assets, 'BRAND_PROFILE_PATH', brand_profile_path)
    monkeypatch.setattr(long_form, 'BRAND_PROFILE_PATH', brand_profile_path)
    monkeypatch.setattr(produce, 'BRAND_PROFILE_PATH', brand_profile_path)


@pytest.fixture(autouse=True)
def synthetic_workflow_music(monkeypatch):
    """Production tests exercise orchestration without importing models or using a GPU."""
    import shutil
    import wave

    from healthvideo.workflows import produce

    def generate(mood, *, seconds, out, seed, **kwargs):
        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as audio:
            audio.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * 2 * 480)
        return out

    def mix(narration, music, *, out, **kwargs):
        shutil.copyfile(narration, out)
        return out

    monkeypatch.setattr(produce, "generate_music", generate)
    monkeypatch.setattr(produce, "mix_with_ducking", mix)


@pytest.fixture
def artwork_brand(tmp_path, monkeypatch):
    from healthvideo.domain import brand

    data = read_yaml(brand.Path("profiles/brand.vi.yaml"))
    artwork = {}
    for pose in [item.value for item in MascotPose]:
        path = f"assets/brand/mascot/{pose}.png"
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        content = png_bytes()
        target.write_bytes(content)
        artwork[pose] = {"path": path, "sha256": sha256(content).hexdigest()}
    data["mascot"]["artwork"] = artwork
    monkeypatch.setattr(brand, "REPO_ROOT", tmp_path, raising=False)
    return data, tmp_path


@pytest.fixture(autouse=True)
def synthetic_workflow_illustrations(monkeypatch):
    """Keep production orchestration tests independent of FLUX weights and CUDA."""
    from PIL import Image

    from healthvideo.render import thumbnail
    from healthvideo.workflows import produce

    def generate(prompt, *, out, width, height, seed, **kwargs):
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), "green").save(out, format="PNG")
        return out

    monkeypatch.setattr(produce, "generate_illustration", generate)
    monkeypatch.setattr(thumbnail, "generate_illustration", generate)


@pytest.fixture(autouse=True)
def no_real_imgtools(monkeypatch, tmp_path_factory):
    """Never run Real-ESRGAN/rembg (GPU) or read the shared imgtools cache from tests (3D.57).

    Tests that exercise post-processing inject a fake runner and their own repo/cache.
    """
    from healthvideo.visuals import postprocess

    # Per-test path, created only if a test's fake tool actually writes to the cache.
    sandbox = tmp_path_factory.getbasetemp() / "no-imgtools" / uuid4().hex
    monkeypatch.setenv(postprocess.IMGTOOLS_PYTHON_ENV, str(sandbox / "missing/python.exe"))
    monkeypatch.setattr(postprocess, "postprocess_cache", lambda repo=None: sandbox / "imgtools-cache")


@pytest.fixture(autouse=True)
def synthetic_workflow_alignment(monkeypatch):
    """Never load local ASR models in orchestration tests."""
    from healthvideo.workflows import produce

    monkeypatch.setattr(produce, "align_lines", lambda *args, **kwargs: {})


@pytest.fixture(autouse=True)
def legacy_fixture_speech_rate(monkeypatch):
    """Synthetic R5 fixtures were sized at the retired voice's 16.39 chars/s."""
    from healthvideo.render import timing

    monkeypatch.setattr(timing, 'FALLBACK_CHARACTERS_PER_SECOND', 16.39181649101054)
