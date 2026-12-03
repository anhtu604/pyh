import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from json import loads
from pathlib import Path

import yaml

TOOL = Path(__file__).resolve().parents[2] / "tools/replay_snapshot.py"


def test_snapshot_cli_requires_a_safe_case_name(tmp_path):
    result = subprocess.run(
        [sys.executable, str(TOOL), "demo", "--case", "../escape", "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "invalid case name" in result.stderr


def test_snapshot_filters_and_preserves_inputs(tmp_path):
    source = tmp_path / "live"
    revision = source / "projects/demo/revisions/001"
    files = {
        source / "projects/demo/project.yaml": b"active_revision: '001'\n",
        revision / "script/script.yaml": b"lines: []\n",
        revision / "storyboard/storyboard.yaml": b"quality_profile: r5_v1\r\ntitle: Demo\r\n",
        revision / "evidence/source-cache/book.txt": b"full text",
        revision / "evidence/paper.txt": b"full text",
        revision / "audio/line.wav": b"audio",
        source / "src/healthvideo/audio/synth.py": b"# module\r\n",
        revision / "assets/picture.png": b"image",
        source / "topics/logs/demo/agent.log": b"verbose output",
        source / "topics/logs/demo/20261203T123602311180-agy.log": b"Validation passed.\n",
        source / "topics/logs/demo/blocked.txt": b"line1\r\nline2\n",
        source / "topics/logs/activity.jsonl": (
            b'{"slug":"demo","at":"2026-12-03T10:00:00Z"}\n'
            b'{"slug":"demo","at":"2026-12-03T10:39:00Z"}\r\n'
            b'{"slug":"other","at":"2026-12-03T10:39:00Z"}\n'
            b'{"slug":"demo","at":'
        ),
        source / "topics/queue.yaml": b"version: 1\nentries: [{slug: demo}, {slug: other}]\n",
        source / ".env": b"key=secret",
    }
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("replay_snapshot", TOOL)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    case = tmp_path / "case"
    window = tuple(datetime.fromisoformat(at) for at in ("2026-12-03T10:30:00Z", "2026-12-03T10:40:00Z"))
    module.capture(source, "demo", case, commit="test", activity_window=window,
                   agent_logs=("20261203T123602311180-agy.log",))
    assert (case / "projects/demo/revisions/001/script/script.yaml").read_bytes() == b"lines: []\n"
    assert yaml.safe_load((case / "topics/queue.yaml").read_bytes())["entries"] == [{"slug": "demo"}]
    assert (case / "topics/logs/demo/blocked.txt.xz").is_file()
    metadata = loads((case / "replay.json").read_bytes())
    assert metadata["code_version"] == "test"
    assert datetime.fromisoformat(metadata["captured_at"]).tzinfo == UTC
    snapshot = (case / "SNAPSHOT.md").read_text(encoding="utf-8")
    assert metadata["captured_at"] in snapshot
    assert metadata["code_digests"]["src/healthvideo/audio/synth.py"] == [
        sha256(b"# module\r\n").hexdigest(), sha256(b"# module\n").hexdigest(),
    ]
    digests = metadata["digests"]
    assert digests["projects/demo/revisions/001/script/script.yaml"] == sha256(b"lines: []\n").hexdigest()
    assert digests["projects/demo/revisions/001/storyboard/storyboard.yaml"] == (
        sha256(b"quality_profile: r5_v1\r\ntitle: Demo\r\n").hexdigest()
    )
    assert digests["topics/logs/demo/blocked.txt"] == sha256(b"line1\r\nline2\n").hexdigest()
    stubs = metadata["stubs"]
    assert stubs["projects/demo/revisions/001/evidence/paper.txt"] == sha256(b"full text").hexdigest()
    assert stubs["projects/demo/revisions/001/assets/picture.png"] == sha256(b"image").hexdigest()
    assert not any(path.name in {".env", "paper.txt", "book.txt", "line.wav", "picture.png",
                                 "agent.log"} for path in case.rglob("*"))

    # Simulate Git core.autocrlf rewriting uncompressed text files in both directions.
    script_case = case / "projects/demo/revisions/001/script/script.yaml"
    board_case = case / "projects/demo/revisions/001/storyboard/storyboard.yaml"
    script_case.write_bytes(b"lines: []\r\n")
    board_case.write_bytes(b"quality_profile: r5_v1\ntitle: Demo\n")

    from tests.replay import test_replay

    restored = tmp_path / "restored"
    test_replay._restore(case, restored)
    assert (restored / "projects/demo/revisions/001/script/script.yaml").read_bytes() == b"lines: []\n"
    assert (restored / "projects/demo/revisions/001/storyboard/storyboard.yaml").read_bytes() == (
        b"quality_profile: r5_v1\r\ntitle: Demo\r\n"
    )
    assert (restored / "topics/logs/demo/blocked.txt").read_bytes() == b"line1\r\nline2\n"
    assert (restored / "topics/logs/activity.jsonl").read_bytes() == (
        b'{"slug":"demo","at":"2026-12-03T10:39:00Z"}\r\n'
    )
    assert (restored / "topics/logs/demo/20261203T123602311180-agy.log").read_bytes() == b"Validation passed.\n"
