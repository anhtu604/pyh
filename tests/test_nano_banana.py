import base64
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from PIL import Image

from healthvideo import omniroute
from healthvideo.storage.files import sha256_file
from healthvideo.visuals import flux, illustration, nano_banana
from healthvideo.workflows import incidents, produce
from healthvideo.workflows.produce import generate_illustration as dispatch_illustration

PROMPT = "Bàn tay đặt một bát cơm trên bàn gỗ trong bếp Việt Nam."
BLOCKED = "This service has been disabled in this account for violation of Terms of Service"
CAPACITY = "No capacity available for model antigravity/gemini-nano-banana-3"


def _png_response(color="teal") -> BytesIO:
    buffer = BytesIO()
    Image.new("RGB", (1344, 768), color).save(buffer, format="PNG")
    return BytesIO(json.dumps({"data": [{"b64_json": base64.b64encode(buffer.getvalue()).decode()}]}).encode())


def _http_error(code, message):
    return HTTPError("http://127.0.0.1:20128/v1/images/generations", code, "", {}, BytesIO(message.encode()))


@pytest.fixture
def router(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "brand.vi.yaml").write_bytes(
        (nano_banana.REPO_ROOT / "profiles/brand.vi.yaml").read_bytes()
    )
    (profiles / "omniroute.yaml").write_text("enabled: true\nkey_file: synthetic-key\n", encoding="utf-8")
    (tmp_path / "synthetic-key").write_text("fixture-only", encoding="utf-8")
    monkeypatch.setattr(nano_banana, "REPO_ROOT", tmp_path)
    ready = []
    monkeypatch.setattr(omniroute, "ensure_ready", ready.append)
    monkeypatch.setattr(nano_banana, "urlopen", lambda *_a, **_kw: pytest.fail("unexpected HTTP call"))
    return ready


def test_png_receipt_style_and_cache(tmp_path, monkeypatch, router):
    def respond(request, *, timeout):
        assert timeout > 0
        assert request.full_url == "http://127.0.0.1:20128/v1/images/generations"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer fixture-only"
        body = json.loads(request.data)
        prompt = body.pop("prompt")
        assert prompt.startswith(PROMPT + "\n")
        assert prompt.count("PYH illustration style:") == 1
        assert all(word in prompt for word in ("#12304A", "#18A6A6", "#F7F4EC", "five digits", "watermarks"))
        assert body == {"model": nano_banana.MODEL_ID, "n": 1, "size": "1792x1024"}
        return _png_response()

    monkeypatch.setattr(nano_banana, "urlopen", respond)
    path = nano_banana.generate_illustration(
        PROMPT, out=tmp_path / "out.png", width=64, height=96, seed=12, refs=(Path("unused.png"),),
    )
    assert router == [tmp_path]
    flux.validate_illustration_png(path, 64, 96)
    expected = {
        "recipe_sha256": nano_banana.illustration_recipe_hash(PROMPT, 64, 96, 12),
        "sha256": sha256_file(path), "model_id": nano_banana.MODEL_ID, "seed": 12,
    }
    assert json.loads(path.with_suffix(".flux.json").read_text()) == {**expected, "refs_ignored": 1}
    assert expected["recipe_sha256"] != flux.illustration_recipe_hash(PROMPT, 64, 96, 12)
    monkeypatch.setattr(nano_banana, "urlopen", lambda *_a, **_kw: pytest.fail("HTTP on cache hit"))
    cached = nano_banana.generate_illustration(PROMPT, out=tmp_path / "cached.png", width=64, height=96, seed=12)
    assert cached.read_bytes() == path.read_bytes()
    assert json.loads(cached.with_suffix(".flux.json").read_text()) == expected
    assert router == [tmp_path]


def test_candidates_use_separate_requests_and_cache_keys(tmp_path, monkeypatch, router):
    responses = iter(["teal", "red", "blue"])
    monkeypatch.setattr(nano_banana, "urlopen", lambda *_a, **_kw: _png_response(next(responses)))
    paths = nano_banana.generate_candidates(PROMPT, out_dir=tmp_path / "candidates", width=64, height=32, seed=12)
    receipts = [json.loads(path.with_suffix(".flux.json").read_text()) for path in paths]
    assert [receipt["seed"] for receipt in receipts] == [12, 13, 14]
    assert len({receipt["recipe_sha256"] for receipt in receipts}) == 3
    assert len({receipt["sha256"] for receipt in receipts}) == 3
    assert router == [tmp_path] * 3


@pytest.mark.parametrize("failure", [
    lambda: _http_error(503, CAPACITY),
    lambda: BytesIO(json.dumps({"error": {"message": CAPACITY}}).encode()),
    lambda: TimeoutError(),
    lambda: URLError(TimeoutError()),
])
def test_retry_then_succeed(tmp_path, monkeypatch, router, failure):
    sleeps, calls = [], []

    def respond(*_args, **_kwargs):
        calls.append(True)
        if len(calls) <= 2:
            response = failure()
            if isinstance(response, Exception):
                raise response
            return response
        return _png_response()

    monkeypatch.setattr(nano_banana, "urlopen", respond)
    monkeypatch.setattr(nano_banana.time, "sleep", sleeps.append)
    nano_banana.generate_illustration(PROMPT, out=tmp_path / "out.png", width=64, height=32, seed=12)
    assert len(calls) == 3
    assert sleeps == [5, 15]


def test_capacity_exhaustion_is_transient(tmp_path, monkeypatch, router):
    calls, sleeps = [], []

    def respond(*_args, **_kwargs):
        calls.append(True)
        raise _http_error(503, CAPACITY)

    monkeypatch.setattr(nano_banana, "urlopen", respond)
    monkeypatch.setattr(nano_banana.time, "sleep", sleeps.append)
    with pytest.raises(incidents.RuntimeIncidentError) as error:
        nano_banana.generate_illustration(PROMPT, out=tmp_path / "out.png", width=64, height=32, seed=12)
    assert error.value.incident.klass == "transient"
    assert len(calls) == 4
    assert sleeps == [5, 15, 45]
    assert not (tmp_path / "out.png").exists()


def test_blocked_account_does_not_retry_or_expose_response(tmp_path, monkeypatch, router):
    calls = []

    def respond(*_args, **_kwargs):
        calls.append(True)
        raise _http_error(403, f"{BLOCKED}; fixture-only")

    monkeypatch.setattr(nano_banana, "urlopen", respond)
    monkeypatch.setattr(nano_banana.time, "sleep", lambda *_: pytest.fail("blocked account retried"))
    with pytest.raises(nano_banana.IllustrationProviderBlocked, match="bị khóa, cần đổi tài khoản") as error:
        nano_banana.generate_illustration(PROMPT, out=tmp_path / "out.png", width=64, height=32, seed=12)
    assert "fixture-only" not in str(error.value)
    assert len(calls) == 1
    assert not (tmp_path / "out.png").exists()


def test_provider_default_and_flux_dispatch(tmp_path, monkeypatch):
    assert illustration.select_provider(tmp_path).names == ("agy_cli", "codex_cli")
    profile = tmp_path / "profiles/illustration.yaml"
    profile.parent.mkdir()
    profile.write_text("illustration_provider: flux\n", encoding="utf-8")
    assert illustration.select_provider(tmp_path).name == "flux"
    monkeypatch.setattr(produce, "select_provider", lambda: illustration.select_provider(tmp_path))
    calls = []

    def fake_flux(prompt, *, out, width, height, seed, runner, refs):
        assert refs == ()
        calls.append((prompt, width, height, seed))
        runner(["flux"], shell=False)
        return out

    monkeypatch.setattr(flux, "generate_illustration", fake_flux)
    monkeypatch.setattr(produce, "_run_generator", lambda *args, **kwargs: calls.append((args, kwargs)))
    path = tmp_path / "out.png"
    assert dispatch_illustration(PROMPT, out=path, width=64, height=32, seed=12) == path
    assert calls[0] == (PROMPT, 64, 32, 12)
    assert calls[1][0][0] == "flux" and calls[1][0][2] == ["flux"]
    assert _usage(tmp_path) == {"flux": 1}
    profile.write_text("illustration_provider: unsupported\n", encoding="utf-8")
    with pytest.raises(ValueError, match="illustration_provider"):
        illustration.select_provider(tmp_path)


def test_switching_provider_keeps_existing_candidates_and_regenerates_only_on_reject(tmp_path):
    from healthvideo.domain.asset_manifest import AssetManifest
    from healthvideo.workflows import visual_review
    from tests.test_flux import illustration_record
    from tests.workflows.test_visual_review import _board, _generate, submit

    board = _board()
    manifest = AssetManifest.model_validate({"assets": [illustration_record()]})
    old = visual_review.ensure_candidates(tmp_path, board, manifest, provider=flux, generate=_generate)
    assert len(old["assets"][0]["candidates"]) == 3
    old_candidates = {item["path"]: item["sha256"] for item in old["assets"][0]["candidates"]}
    calls = []

    def generate(prompt, **options):
        calls.append(prompt)
        return _generate(prompt, **{**options, "seed": options["seed"] + 40})

    # 3D.61: Switching provider must not redraw assets that already have valid candidates.
    kept = visual_review.ensure_candidates(tmp_path, board, manifest, provider=nano_banana, generate=generate)
    assert calls == []
    assert kept["recipes_sha256"] == old["recipes_sha256"]
    assert {item["path"]: item["sha256"] for item in kept["assets"][0]["candidates"]} == old_candidates

    # Only after rejection does the new provider generate its configured candidate count (1) in a fresh dir.
    submit(tmp_path, reject=True)
    new = visual_review.ensure_candidates(tmp_path, board, manifest, provider=nano_banana, generate=generate)
    assert len(calls) == 1
    assert len(new["assets"][0]["candidates"]) == 1
    assert new["recipes_sha256"] == old["recipes_sha256"]
    assert not new["assets"][0]["selected"] and not new["assets"][0]["fallback"]
    assert {item["path"] for item in new["assets"][0]["candidates"]}.isdisjoint(old_candidates)
    assert {path: sha256_file(tmp_path / path) for path in old_candidates} == old_candidates


def _usage(root):
    dates = json.loads((root / "cache/illustration-usage.json").read_text(encoding="utf-8"))
    return next(reversed(dates.values()))


@pytest.fixture
def cli_repo(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "brand.vi.yaml").write_bytes((illustration.REPO_ROOT / "profiles/brand.vi.yaml").read_bytes())
    monkeypatch.setattr(illustration.shutil, "which", lambda command: str(tmp_path / f"{command}.exe"))
    monkeypatch.setattr(illustration, "run_bounded", lambda *_a, **_kw: pytest.fail("unexpected CLI call"))
    return tmp_path


def _generate_cli(root, *, seed=12, name=None):
    return illustration.select_provider(root, name=name).generate_illustration(
        PROMPT, out=root / f"out-{seed}.png", width=64, height=96, seed=seed,
    )


def _cli_png(cwd, *, name=illustration.IMAGE_FILENAME):
    Image.new("RGB", (168, 96), "teal").save(cwd / name, format="PNG")


def test_agy_cli_argv_image_receipt_log_and_no_window(cli_repo, monkeypatch):
    calls = []

    def run(argv, **options):
        calls.append(options["cwd"])
        assert Path(argv[0]).name == "agy.exe" and argv[1] == "-p"
        assert argv[3:] == ["--model", "gemini-4-neon-medium", "--mode", "accept-edits",
                            "--dangerously-skip-permissions", "--print-timeout", "0s"]
        assert argv[2].count(PROMPT) == argv[2].count("PYH illustration style:") == 1
        assert all(text in argv[2] for text in ("exactly ONE image", "generate_image", "SVG", "illustration.png"))
        assert options["stdin"] == subprocess.DEVNULL and options["input"] is None
        assert options["timeout"] == 300 and options["shell"] is False
        if sys.platform == "win32":
            assert options["creationflags"] & subprocess.CREATE_NO_WINDOW
        _cli_png(options["cwd"])
        return subprocess.CompletedProcess(argv, 0, "fixture-output-not-persisted", "")

    monkeypatch.setattr(illustration, "run_bounded", run)
    path = _generate_cli(cli_repo)
    flux.validate_illustration_png(path, 64, 96)
    assert len(calls) == 1 and not calls[0].exists()
    receipt = illustration.read_receipt(path, sha256_file(path))
    assert receipt["model_id"] == "gemini-4-neon-medium" and receipt["provider"] == "agy_cli"
    assert receipt["recipe_sha256"] == illustration.select_provider(cli_repo).illustration_recipe_hash(PROMPT, 64, 96, 12)
    assert _usage(cli_repo) == {"agy_cli": 1}
    log, = (cli_repo / "cache/logs/illustration").glob("*.log")
    assert "Result: ok" in log.read_text(encoding="utf-8")
    assert "fixture-output-not-persisted" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("failure", ["quota", "missing", "wrong_name", "invalid", "timeout"])
def test_cli_retries_with_codex_and_reuses_fallback_cache(cli_repo, monkeypatch, failure):
    calls = []

    def run(argv, **options):
        cwd = options["cwd"]
        calls.append(cwd)
        if len(calls) == 1:
            assert Path(argv[0]).name == "agy.exe"
            if failure == "quota":
                return subprocess.CompletedProcess(argv, 1, "", "429: quota exhausted")
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, 300)
            if failure == "wrong_name":
                _cli_png(cwd, name="different.png")
            if failure == "invalid":
                (cwd / illustration.IMAGE_FILENAME).write_bytes(b"invalid")
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert cwd != calls[0]
        assert Path(argv[0]).name == "codex.exe"
        assert argv[1:] == [
            "exec", "-m", "gpt-6.2-sol", "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox", "-",
        ]
        assert "image_gen" in options["input"] and PROMPT in options["input"]
        assert options["timeout"] == 300 and options["shell"] is False
        _cli_png(cwd)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(illustration, "run_bounded", run)
    path = _generate_cli(cli_repo)
    flux.validate_illustration_png(path, 64, 96)
    receipt = illustration.read_receipt(path, sha256_file(path))
    assert receipt["model_id"] == "gpt-6.2-sol" and receipt["provider"] == "codex_cli"
    assert len(calls) == 2 and not any(cwd.exists() for cwd in calls)
    assert _usage(cli_repo) == {"agy_cli": 1, "codex_cli": 1}
    assert _generate_cli(cli_repo) == path
    assert len(calls) == 2 and _usage(cli_repo) == {"agy_cli": 1, "codex_cli": 1}


@pytest.mark.parametrize("timed_out", [False, True])
def test_cli_account_block_stops_even_during_timeout(cli_repo, monkeypatch, timed_out):
    calls = []

    def run(argv, **options):
        calls.append(argv[0])
        _cli_png(options["cwd"])
        message = f"403 {BLOCKED}; fixture-only"
        if timed_out:
            raise subprocess.TimeoutExpired(argv, 300, stderr=message.encode())
        return subprocess.CompletedProcess(argv, 1, "", message)

    monkeypatch.setattr(illustration, "run_bounded", run)
    with pytest.raises(nano_banana.IllustrationProviderBlocked, match="agy bị khóa") as stopped:
        _generate_cli(cli_repo)
    assert "fixture-only" not in str(stopped.value)
    assert len(calls) == 1 and _usage(cli_repo) == {"agy_cli": 1}
    assert not (cli_repo / "out-12.png").exists()


def test_unrelated_cli_failure_does_not_switch_provider(cli_repo, monkeypatch):
    def run(argv, **_options):
        assert Path(argv[0]).name == "agy.exe"
        return subprocess.CompletedProcess(argv, 1, "", "unknown flag")

    monkeypatch.setattr(illustration, "run_bounded", run)
    with pytest.raises(RuntimeError, match="agy_cli.*cli_error"):
        _generate_cli(cli_repo)
    assert _usage(cli_repo) == {"agy_cli": 1}


def test_daily_limit_stops_at_source_and_cached_images_do_not_count(cli_repo, monkeypatch):
    (cli_repo / "profiles/illustration.yaml").write_text("daily_limit: {agy_cli: 1, codex_cli: 2}\n", encoding="utf-8")
    calls = []

    def run(argv, **options):
        calls.append(Path(argv[0]).stem)
        _cli_png(options["cwd"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(illustration, "run_bounded", run)
    assert _generate_cli(cli_repo).is_file()
    with pytest.raises(incidents.RuntimeIncidentError, match="agy_cli.*trần 1") as stopped:
        _generate_cli(cli_repo, seed=13)
    failure = stopped.value.incident
    until_reset = incidents.preview_decision(cli_repo, "test", failure)
    assert until_reset.action == "retry_after"
    assert incidents.preview_decision(cli_repo, "test", failure, now=until_reset.retry_at).action == "run"
    assert calls == ["agy"]
    assert _generate_cli(cli_repo).is_file() and _usage(cli_repo) == {"agy_cli": 1}
    assert _generate_cli(cli_repo, name="codex_cli").is_file()
    assert calls == ["agy", "codex"] and _usage(cli_repo) == {"agy_cli": 1, "codex_cli": 1}


def test_explicit_omniroute_source_reserves_only_on_cache_miss(tmp_path, monkeypatch, router):
    monkeypatch.setattr(nano_banana, "urlopen", lambda *_a, **_kw: _png_response())
    (tmp_path / "profiles/illustration.yaml").write_text(
        "illustration_provider: nano_banana\ndaily_limit: 1\n", encoding="utf-8",
    )
    assert _generate_cli(tmp_path).is_file()
    assert _generate_cli(tmp_path).is_file()
    with pytest.raises(incidents.RuntimeIncidentError, match="nano_banana.*trần 1"):
        _generate_cli(tmp_path, seed=13)
    assert router == [tmp_path] and _usage(tmp_path) == {"nano_banana": 1}
