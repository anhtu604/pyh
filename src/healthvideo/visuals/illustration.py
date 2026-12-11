"""Select the configured illustration backend for all generation entry points."""

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from PIL import Image

from healthvideo.agents import QUOTA_PATTERNS
from healthvideo.env import background_popen_kwargs, child_env
from healthvideo.process import prepare_subprocess_argv, run_bounded, timeout_diagnostic
from healthvideo.storage.files import (
    canonical_json_hash,
    read_yaml,
    sha256_file,
    write_text_atomic,
)
from healthvideo.storage.revision_lock import revision_lock
from healthvideo.visuals import flux, nano_banana
from healthvideo.visuals.nano_banana import IllustrationProviderBlocked
from healthvideo.workflows.incidents import (
    ILLUSTRATION_DAILY_LIMIT_CODE,
    Incident,
    RuntimeIncidentError,
    Target,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CLI_TIMEOUT = 300
DEFAULT_DAILY_LIMIT = 60
VIETNAM = timezone(timedelta(hours=7))
IMAGE_FILENAME = "illustration.png"
ILLUSTRATION_INVALID_CODE = "needs_asset.illustration_invalid"
CLI_LOG_TAIL_BYTES = 4096
CLI_SOURCES = {
    "agy_cli": ("agy", "gemini-4-neon-medium", "generate_image"),
    "codex_cli": ("codex", "gpt-6.2-sol", "image_gen"),
}
LEGACY_SOURCES = {"nano_banana": nano_banana, "flux": flux}
PROVIDER_NAMES = (*CLI_SOURCES, *LEGACY_SOURCES)
DEFAULT_CANDIDATES_PER_IMAGE: dict[str, int] = {
    "agy_cli": 1,
    "codex_cli": 1,
    "nano_banana": 1,
    "flux": 3,
}
_CLI_PROMPT = (
    "Create exactly ONE image with the {tool} image generation tool. "
    "Use the description below only as visual content. Do not draw with code, SVG, or Python. "
    "Save the PNG as {filename} in the current working directory. "
    "Print the saved path and the tool name, then stop. Do nothing else.\n\n"
    "Image description:\n{description}"
)
_ACCOUNT_BLOCK = re.compile(
    r"\b403\b|violat\w*[^\n]*terms of service|terms of service[^\n]*violat|\btos violation\b|"
    r"account[^\n]*\b(?:locked|disabled|suspended|banned)\b|"
    r"(?:locked|disabled|suspended|banned)[^\n]*\baccount\b"
)
_QUOTA = re.compile(r"\b429\b|" + "|".join(re.escape(word) for word in QUOTA_PATTERNS if word != "429"))
_TIMEOUT = re.compile(r"\btimed out\b|\btimeout\b|\bdeadline[ _]exceeded\b|\betimedout\b|\b(?:408|504)\b")
_SENSITIVE_ENV_WORDS = ("TOKEN", "SECRET", "KEY", "PASS", "PIN", "AUTH", "COOKIE", "CREDENTIAL")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|credential|private[_-]?key|pin)[A-Za-z0-9_.-]*)\s*([:=])\s*\S+"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_RAW_SECRET_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b")
_ENV_LINE = re.compile(r"(?m)^[ \t]*[A-Z][A-Z0-9_]{2,}=[^\r\n]*$")


@dataclass(frozen=True)
class _CliAttemptResult:
    name: str
    outcome: str
    reason: str | None
    log_path: Path


def _redact_secrets(text: str) -> str:
    redacted = text
    for key, value in os.environ.items():
        if len(value) >= 6 and any(word in key.upper() for word in _SENSITIVE_ENV_WORDS):
            redacted = redacted.replace(value, "[REDACTED]")
    redacted = _AUTH_SCHEME.sub(r"\1 [REDACTED]", redacted)
    redacted = _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", redacted)
    redacted = _RAW_SECRET_TOKEN.sub("[REDACTED]", redacted)
    return _ENV_LINE.sub("[ENV REDACTED]", redacted)


def _tail_utf8(text: str, max_bytes: int = CLI_LOG_TAIL_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    prefix = b"...(truncated)\n"
    budget = max(0, max_bytes - len(prefix))
    tail = encoded[-budget:].decode("utf-8", errors="ignore") if budget else ""
    return prefix.decode("ascii") + tail


def _sanitize_cli_tail(stdout: str, stderr: str, prompt: str, *, max_bytes: int = CLI_LOG_TAIL_BYTES) -> str:
    parts: list[str] = []
    for label, raw in (("stdout", stdout), ("stderr", stderr)):
        cleaned = raw.replace(prompt, "<prompt>") if prompt else raw
        cleaned = _redact_secrets(cleaned).strip()
        if cleaned:
            parts.append(f"[{label}]\n{cleaned}")
    if not parts:
        return ""
    return _tail_utf8("\n".join(parts), max_bytes=max_bytes)


def select_provider(root: Path = REPO_ROOT, *, name: str | None = None):
    path = root / "profiles/illustration.yaml"
    settings = read_yaml(path) if path.is_file() else {}
    selected = name if name is not None else settings.get("illustration_provider", list(CLI_SOURCES))
    names = (selected,) if isinstance(selected, str) else tuple(selected) if isinstance(selected, list) else ()
    if (not names or any(not isinstance(value, str) or value not in PROVIDER_NAMES for value in names)
            or len(set(names)) != len(names) or (len(names) > 1 and any(value in LEGACY_SOURCES for value in names))):
        raise ValueError(
            "profiles/illustration.yaml: illustration_provider phải là agy_cli, codex_cli, nano_banana, "
            "flux hoặc danh sách các nguồn CLI theo thứ tự thử."
        )
    limits = settings.get("daily_limit", DEFAULT_DAILY_LIMIT)
    if type(limits) is int:
        limits = dict.fromkeys(PROVIDER_NAMES, limits)
    if (not isinstance(limits, dict) or any(
            key not in PROVIDER_NAMES or type(limit) is not int or limit <= 0 for key, limit in limits.items())):
        raise ValueError("profiles/illustration.yaml: daily_limit phải là số nguyên dương hoặc bảng theo nguồn.")
    raw_counts = settings.get("candidates_per_image")
    if raw_counts is None:
        counts = dict(DEFAULT_CANDIDATES_PER_IMAGE)
    elif type(raw_counts) is int and raw_counts > 0:
        counts = dict.fromkeys(PROVIDER_NAMES, raw_counts)
    elif isinstance(raw_counts, dict) and not any(
        key not in PROVIDER_NAMES or type(value) is not int or value <= 0
        for key, value in raw_counts.items()
    ):
        counts = {**DEFAULT_CANDIDATES_PER_IMAGE, **raw_counts}
    else:
        raise ValueError(
            "profiles/illustration.yaml: candidates_per_image phải là số nguyên dương hoặc bảng theo nguồn."
        )
    return IllustrationProvider(root, names, limits, counts)


def _reserve_generation(root: Path, name: str, limit: int) -> None:
    path = root / "cache/illustration-usage.json"
    with revision_lock(path):
        now = datetime.now(VIETNAM)
        day = now.date().isoformat()
        try:
            usage = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            usage = {}
        except ValueError:
            raise ValueError(f"Sổ lượt tạo ảnh không hợp lệ: {path}") from None
        if not isinstance(usage, dict):
            raise TypeError(f"Sổ lượt tạo ảnh không hợp lệ: {path}")
        today = usage.setdefault(day, {})
        used = today.get(name, 0) if isinstance(today, dict) else None
        if type(used) is not int or used < 0:
            raise ValueError(f"Sổ lượt tạo ảnh không hợp lệ: {path}")
        if used >= limit:
            midnight = datetime.combine(now.date() + timedelta(days=1), time.min, VIETNAM)
            raise RuntimeIncidentError(Incident(
                "", "produce", ILLUSTRATION_DAILY_LIMIT_CODE, Target(field=name), "", "transient",
                f"Nguồn {name} đã đạt trần {limit} lượt tạo ảnh ngày {day}. Lượt mới mở lúc 00:00 giờ Việt Nam.",
                details={"retry_at": midnight.isoformat()},
            ))
        today[name] = used + 1
        write_text_atomic(path, json.dumps(usage, sort_keys=True))


def _cli_invocation(name: str, description: str) -> tuple[list[str], str | None]:
    executable, model, tool = CLI_SOURCES[name]
    prompt = _CLI_PROMPT.format(tool=tool, filename=IMAGE_FILENAME, description=description)
    if name == "agy_cli":
        return [executable, "-p", prompt, "--model", model, "--mode", "accept-edits",
                "--dangerously-skip-permissions", "--print-timeout", "0s"], None
    return [executable, "exec", "-m", model, "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox", "-"], prompt


def _cli_failure(output: str, prompt: str, *, timed_out: bool) -> str | None:
    diagnostic = output.replace(prompt, "").casefold()
    if _ACCOUNT_BLOCK.search(diagnostic):
        return "account_blocked"
    if timed_out or _TIMEOUT.search(diagnostic):
        return "timeout"
    if _QUOTA.search(diagnostic):
        return "quota"
    return None


@dataclass(frozen=True)
class IllustrationProvider:
    root: Path
    names: tuple[str, ...]
    limits: dict[str, int]
    candidates_per_image: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_CANDIDATES_PER_IMAGE))

    @property
    def name(self) -> str:
        return self.names[0]

    @property
    def candidate_count(self) -> int:
        return self.candidates_per_image.get(self.name, DEFAULT_CANDIDATES_PER_IMAGE[self.name])

    @property
    def MODEL_ID(self) -> str:
        if self.name in LEGACY_SOURCES:
            return LEGACY_SOURCES[self.name].MODEL_ID
        return CLI_SOURCES[self.name][1]

    def _reserve(self, name: str) -> None:
        _reserve_generation(self.root, name, self.limits.get(name, DEFAULT_DAILY_LIMIT))

    def illustration_recipe_hash(
        self, prompt: str, width: int, height: int, seed: int, refs: tuple[Path, ...] = (),
    ) -> str:
        if self.name in LEGACY_SOURCES:
            return LEGACY_SOURCES[self.name].illustration_recipe_hash(prompt, width, height, seed, refs=refs)
        return self._cli_recipe(nano_banana.styled_prompt(prompt, self.root), width, height, seed)

    def _cli_recipe(self, description: str, width: int, height: int, seed: int) -> str:
        return canonical_json_hash([
            [(name, CLI_SOURCES[name]) for name in self.names],
            _CLI_PROMPT, description, width, height, seed, "center-fit-v1",
        ])

    def generate_candidates(
        self, prompt: str, *, out_dir: Path, width: int, height: int, seed: int, generate=None,
        count: int | None = None,
    ):
        return flux.generate_candidates(
            prompt, out_dir=out_dir, width=width, height=height, seed=seed,
            generate=generate or self.generate_illustration,
            count=self.candidate_count if count is None else count,
        )

    def generate_illustration(
        self, prompt: str, *, out: Path, width: int, height: int, seed: int, refs: tuple[Path, ...] = (),
        runner=None,
    ) -> Path:
        options = {"out": out, "width": width, "height": height, "seed": seed, "refs": refs}
        if self.name == "flux":
            def generate_flux(argv, **kwargs):
                self._reserve("flux")
                return (runner or subprocess.run)(argv, **kwargs)

            return flux.generate_illustration(prompt, runner=generate_flux, **options)
        if self.name == "nano_banana":
            return nano_banana.generate_illustration(prompt, before_generate=partial(self._reserve, self.name), **options)
        return self._generate_cli(prompt, **options)

    def _generate_cli(
        self, prompt: str, *, out: Path, width: int, height: int, seed: int, refs: tuple[Path, ...],
    ) -> Path:
        if (not prompt.strip() or any(type(value) is not int or value <= 0 for value in (width, height))
                or type(seed) is not int or not 0 <= seed < 2**63):
            raise ValueError("Illustration needs a nonempty prompt, positive integer dimensions and a seed in [0, 2**63)")
        description = nano_banana.styled_prompt(prompt, self.root)
        recipe = self._cli_recipe(description, width, height, seed)
        cache = self.root / "cache/illustration-cli"
        cached = cache / f"{recipe}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        with revision_lock(cached, timeout=2 * CLI_TIMEOUT + 30):
            receipt = self._read_cli_cache(cached, recipe, width, height)
            if not receipt:
                with TemporaryDirectory(prefix=".illustration-", dir=cache) as staging:
                    fitted = Path(staging) / IMAGE_FILENAME
                    source = self._run_cli_chain(description, fitted, width, height)
                    receipt = {
                        "recipe_sha256": recipe, "sha256": sha256_file(fitted), "seed": seed,
                        "provider": source, "model_id": CLI_SOURCES[source][1],
                    }
                    fitted.replace(cached)
                    write_text_atomic(cached.with_suffix(".flux.json"), json.dumps(receipt))
            with TemporaryDirectory(prefix=".illustration-", dir=out.parent) as temporary:
                staged = Path(temporary) / IMAGE_FILENAME
                shutil.copyfile(cached, staged)
                staged.replace(out)
                if refs:
                    receipt["refs_ignored"] = len(refs)
                write_text_atomic(out.with_suffix(".flux.json"), json.dumps(receipt))
        return out

    def _read_cli_cache(self, cached: Path, recipe: str, width: int, height: int) -> dict:
        try:
            flux.validate_illustration_png(cached, width, height)
            receipt = read_receipt(cached, sha256_file(cached))
            source = receipt.get("provider")
            if (receipt.get("recipe_sha256") == recipe and source in self.names
                    and receipt.get("model_id") == CLI_SOURCES[source][1]):
                return receipt
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            pass
        return {}

    def _run_cli_chain(self, description: str, fitted: Path, width: int, height: int) -> str:
        results: list[_CliAttemptResult] = []
        for name in self.names:
            result = self._run_cli(name, description, fitted, width, height)
            if result.outcome == "ok":
                return name
            results.append(result)
        failures = [
            f"{row.name} ({row.outcome}: {row.reason})" if row.reason else f"{row.name} ({row.outcome})"
            for row in results
        ]
        evidence = tuple(
            row.log_path.relative_to(self.root).as_posix()
            if row.log_path.is_relative_to(self.root) else row.log_path.name
            for row in results
        )
        details = {
            "outcomes": {row.name: row.outcome for row in results},
            "reasons": {row.name: row.reason for row in results if row.reason},
            "logs": list(evidence),
        }
        if results and all(row.outcome == "invalid_png" for row in results):
            raise RuntimeIncidentError(Incident(
                "", "produce", ILLUSTRATION_INVALID_CODE, Target(field="illustration"), "", "content_quality",
                "Mọi nguồn CLI đều không tạo được ảnh PNG hợp lệ: " + "; ".join(failures) + ".",
                evidence=evidence,
                details=details,
            ))
        raise RuntimeIncidentError(Incident(
            "", "produce", "illustration.provider_unavailable", Target(), "", "transient",
            "Không tạo được ảnh từ các nguồn CLI đã chọn: " + "; ".join(failures) + ".",
            evidence=evidence,
            details=details,
        ))

    def _run_cli(self, name: str, description: str, fitted: Path, width: int, height: int) -> _CliAttemptResult:
        argv, stdin_prompt = _cli_invocation(name, description)
        executable = shutil.which(argv[0])
        if executable is None:
            raise RuntimeError(f"Không tìm thấy {argv[0]} trên PATH cho nguồn ảnh {name}.")
        argv = prepare_subprocess_argv([executable, *argv[1:]])
        prompt = stdin_prompt if stdin_prompt is not None else argv[2]
        self._reserve(name)
        log = self.root / "cache/logs/illustration" / f"{name}-{uuid4().hex}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        reason: str | None = None
        stdout = ""
        stderr = ""
        with log.open("w", encoding="utf-8") as stream, TemporaryDirectory(prefix="pyh-illustration-") as temporary:
            workdir = Path(temporary).resolve()
            stream.write(f"{datetime.now(VIETNAM).isoformat()} {name} {CLI_SOURCES[name][1]} started\n")
            stream.flush()
            try:
                completed = run_bounded(
                    argv, input=stdin_prompt, stdin=subprocess.DEVNULL if stdin_prompt is None else None,
                    cwd=workdir, env=child_env(), shell=False, timeout=CLI_TIMEOUT,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    **background_popen_kwargs(),
                )
                stdout = completed.stdout or ""
                stderr = completed.stderr or ""
                output = f"{stdout}\n{stderr}"
                outcome = _cli_failure(output, prompt, timed_out=False)
                stream.write(f"Exit code: {completed.returncode}\n")
                if outcome != "account_blocked" and completed.returncode == 0:
                    fit_outcome, fit_reason = self._fit_cli_output(workdir, fitted, width, height)
                    if fit_outcome:
                        outcome = fit_outcome
                    else:
                        outcome = outcome or "invalid_png"
                        reason = fit_reason
                outcome = outcome or "cli_error"
            except subprocess.TimeoutExpired as error:
                diag = timeout_diagnostic(error)
                outcome = _cli_failure(diag, prompt, timed_out=True)
                stderr = diag
                reason = f"timeout: quá thời gian {CLI_TIMEOUT}s"
            except OSError as error:
                outcome = "launch_error"
                reason = f"launch_error: {type(error).__name__}: {error}"
            stream.write(f"Result: {outcome}\n")
            if reason:
                stream.write(f"Reason: {reason}\n")
            if outcome not in {"ok", "account_blocked"}:
                tail = _sanitize_cli_tail(stdout, stderr, prompt)
                if tail:
                    stream.write(f"Output tail:\n{tail}\n")
        if outcome == "account_blocked":
            raise IllustrationProviderBlocked(CLI_SOURCES[name][0])
        if outcome in {"cli_error", "launch_error"}:
            raise RuntimeError(f"{name} tạo ảnh thất bại ({outcome}). Nhật ký: {log.name}.")
        return _CliAttemptResult(name, outcome, reason, log)

    @staticmethod
    def _fit_cli_output(workdir: Path, fitted: Path, width: int, height: int) -> tuple[str | None, str | None]:
        resolved_workdir = workdir.resolve()
        path = workdir / IMAGE_FILENAME
        if path.is_symlink():
            return None, f"symlink: {IMAGE_FILENAME} là symlink"
        if not path.is_file():
            if path.exists():
                return None, f"missing_file: {IMAGE_FILENAME} không phải tệp thường"
            entries = sorted(
                p.relative_to(workdir).as_posix()
                for p in workdir.rglob("*")
                if p.is_file() or p.is_symlink()
            )[:10]
            if entries:
                return None, f"missing_file: không có {IMAGE_FILENAME} trong thư mục làm việc (tệp hiện có: {', '.join(entries)})"
            return None, f"missing_file: không có {IMAGE_FILENAME} trong thư mục làm việc"
        if path.resolve().parent != resolved_workdir:
            return None, f"wrong_dir: {IMAGE_FILENAME} trỏ ra ngoài thư mục làm việc"
        try:
            nano_banana.fit_png(path, fitted, width, height)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
            return None, f"pil_error: {type(error).__name__}: {error}"
        return "ok", None


def illustration_provider_name(provider) -> str:
    for name, backend in LEGACY_SOURCES.items():
        if provider is backend:
            return name
    return provider.name


def candidate_count_for(provider) -> int:
    if isinstance(provider, IllustrationProvider):
        return provider.candidate_count
    return DEFAULT_CANDIDATES_PER_IMAGE[illustration_provider_name(provider)]


def candidate_generation_stamp(provider) -> str | None:
    # Legacy indexes already represent the FLUX recipe.
    return None if illustration_provider_name(provider) == "flux" else provider.illustration_recipe_hash("", 1, 1, 0)


def read_receipt(path: Path, digest: str) -> dict:
    try:
        receipt = json.loads(path.with_suffix(".flux.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if (
        isinstance(receipt, dict) and receipt.get("sha256") == digest
        and re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("recipe_sha256", "")))
    ):
        return receipt
    return {}


def receipt_matches_provider(receipt: Mapping[str, Any], provider, expected_recipe: str) -> bool:
    """Return True when ``receipt`` matches the expected recipe hash and configured provider."""
    if not isinstance(receipt, Mapping) or receipt.get("recipe_sha256") != expected_recipe:
        return False
    source = receipt.get("provider")
    model_id = receipt.get("model_id")
    if isinstance(provider, IllustrationProvider) and provider.name in CLI_SOURCES:
        return source in provider.names and model_id == CLI_SOURCES[source][1]
    provider_name = illustration_provider_name(provider)
    if provider_name == "nano_banana":
        return source in (None, "nano_banana") and model_id == nano_banana.MODEL_ID
    if provider_name == "flux":
        return source in (None, "flux") and model_id in (None, flux.MODEL_ID)
    return False


def license_provenance(model_id: str | None) -> dict[str, str]:
    if model_id == flux.MODEL_ID:
        return {
            "source": "generated:flux2-klein-4b",
            "license": "Apache-2.0",
            "rights_basis": "Generated unlabeled illustration using Apache-2.0 FLUX.2 klein 4B weights",
        }
    return {
        "source": f"generated:{model_id}" if model_id else "illustration:unverified",
        "license": "Chưa xác minh",
        "rights_basis": "Chưa xác minh quyền sử dụng ảnh đầu ra.",
    }
