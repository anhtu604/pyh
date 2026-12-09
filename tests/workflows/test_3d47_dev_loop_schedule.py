"""Regression tests for 3D.47: dev-loop Task Scheduler absolute paths, WorkingDirectory, verification, status, and audit."""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from healthvideo.cli import app as cli_app
from healthvideo.workflows import audit, dev_loop

REAL_BROKEN_SCHTASKS_LIST = """
Folder: \\
HostName:                             ANHTU
TaskName:                             \\ProtectYourHealth-DevLoop
Next Run Time:                        10/12/2026 2:33:00 SA
Status:                               Ready
Logon Mode:                           Interactive only
Last Run Time:                        10/12/2026 1:33:01 SA
Last Result:                          -2147024894
Author:                               ANHTU\\anhtu
Task To Run:                          .venv\\Scripts\\pythonw.exe -m healthvideo.workflows.dev_loop --once --root "E:\\Protect Your Health"
Start In:                             N/A
Comment:                              N/A
Scheduled Task State:                 Enabled
"""

REAL_BROKEN_SCHTASKS_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Actions Context="Author">
    <Exec>
      <Command>.venv\\Scripts\\pythonw.exe</Command>
      <Arguments>-m healthvideo.workflows.dev_loop --once --root "E:\\Protect Your Health"</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _make_spaced_venv_root(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "Protect Your Health"
    if sys.platform == "win32":
        py_exe = root / ".venv" / "Scripts" / "pythonw.exe"
        py_exe.parent.mkdir(parents=True, exist_ok=True)
        py_exe.write_bytes(b"")
        (root / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    else:
        py_exe = root / ".venv" / "bin" / "python"
        py_exe.parent.mkdir(parents=True, exist_ok=True)
        py_exe.write_bytes(b"")
    return root, py_exe


def _render_schtasks_list(
    *,
    task_to_run: str,
    last_result: int,
    start_in: str = "N/A",
    state: str = "Enabled",
) -> str:
    return (
        "\n"
        "Folder: \\\n"
        "HostName:                             TESTHOST\n"
        "TaskName:                             \\ProtectYourHealth-DevLoop\n"
        "Next Run Time:                        10/12/2026 2:33:00 SA\n"
        "Status:                               Ready\n"
        "Last Run Time:                        10/12/2026 1:33:01 SA\n"
        f"Last Result:                          {last_result}\n"
        f"Task To Run:                          {task_to_run}\n"
        f"Start In:                             {start_in}\n"
        f"Scheduled Task State:                 {state}\n"
    )


def test_install_schedule_argv_and_xml_use_absolute_quoted_paths_with_spaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, venv_py = _make_spaced_venv_root(tmp_path)
    resolved_root = root.resolve()
    resolved_py = venv_py.parent.resolve() / venv_py.name

    # Pass a relative Path(".") from inside the spaced root (exact trigger of the original bug).
    monkeypatch.chdir(resolved_root)

    install_argv = dev_loop.build_install_schedule_argv(Path("."))
    assert install_argv[:4] == ["schtasks", "/Create", "/TN", dev_loop.DEFAULT_TASK_NAME]
    assert "/TR" in install_argv
    tr_cmd = install_argv[install_argv.index("/TR") + 1]
    assert tr_cmd.startswith((f'"{resolved_py}" ', f"'{resolved_py}' "))
    assert f'--root "{resolved_root}"' in tr_cmd or f"--root '{resolved_root}'" in tr_cmd
    assert not tr_cmd.startswith(".venv")

    xml_text = dev_loop.build_schedule_task_xml(Path("."), interval_minutes=60)
    parsed_xml = ET.fromstring(xml_text)
    exec_nodes = [el for el in parsed_xml.iter() if el.tag.rsplit("}", 1)[-1] == "Exec"]
    assert len(exec_nodes) == 1
    exec_fields = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in exec_nodes[0]}
    assert exec_fields["Command"] == (f'"{resolved_py}"' if sys.platform == "win32" else str(resolved_py))
    assert f'--root "{resolved_root}"' in exec_fields["Arguments"] or str(resolved_root) in exec_fields["Arguments"]
    assert exec_fields["WorkingDirectory"] == str(resolved_root)
    intervals = [el.text for el in parsed_xml.iter() if el.tag.rsplit("}", 1)[-1] == "Interval"]
    assert intervals == ["PT60M"]

    seen: list[list[str]] = []
    saved_xml: list[str] = []

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        if argv[1] == "/Create":
            xml_file = Path(argv[argv.index("/XML") + 1])
            saved_xml.append(xml_file.read_text(encoding="utf-16"))
            return subprocess.CompletedProcess(argv, 0, "SUCCESS: The scheduled task has been created.", "")
        if argv[1] == "/Query":
            return subprocess.CompletedProcess(argv, 0, saved_xml[-1], "")
        raise AssertionError(f"Unexpected schtasks call: {argv}")

    res = dev_loop.install_schedule(Path("."), runner=fake_run)
    assert res["ok"] is True
    assert res["verified"] is True
    assert Path(res["registered_executable"]) == resolved_py
    assert Path(res["working_directory"]) == resolved_root
    assert seen[0][:4] == ["schtasks", "/Create", "/TN", dev_loop.DEFAULT_TASK_NAME]
    assert "/XML" in seen[0]
    assert seen[1] == ["schtasks", "/Query", "/TN", dev_loop.DEFAULT_TASK_NAME, "/XML"]


def test_resolve_schedule_python_falls_back_to_sys_executable_pythonw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_venv = tmp_path / "Global Venv" / "Scripts"
    fake_venv.mkdir(parents=True)
    fake_py = fake_venv / "python.exe"
    fake_pyw = fake_venv / "pythonw.exe"
    fake_py.write_bytes(b"")
    fake_pyw.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(fake_py))

    worktree = tmp_path / "worktree-no-venv"
    worktree.mkdir()
    resolved = dev_loop.resolve_schedule_python(worktree)
    assert resolved.is_absolute()
    if sys.platform == "win32":
        assert resolved == fake_pyw.resolve()
    else:
        assert resolved == fake_py.resolve()


def test_install_schedule_fails_when_post_query_returns_relative_or_missing_executable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, venv_py = _make_spaced_venv_root(tmp_path)

    # Case 1: post-install schtasks /Query returns a relative path like the real broken task.
    def fake_run_relative(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1] == "/Create":
            return subprocess.CompletedProcess(argv, 0, "SUCCESS", "")
        if argv[1] == "/Query":
            return subprocess.CompletedProcess(argv, 0, REAL_BROKEN_SCHTASKS_XML, "")
        raise AssertionError(argv)

    res_rel = dev_loop.install_schedule(root, python_exe=venv_py, runner=fake_run_relative)
    assert res_rel["ok"] is False
    assert res_rel["verified"] is False
    assert res_rel["stdout"] == ""
    assert "tương đối" in res_rel["stderr"] or "0x80070002" in res_rel["stderr"]

    # Case 2: post-install schtasks /Query returns an absolute path that does not exist on disk.
    missing_exe = root / ".venv" / "Scripts" / "ghost-pythonw.exe"
    missing_xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Actions><Exec>\n"
        f'    <Command>"{missing_exe.resolve()}"</Command>\n'
        f'    <Arguments>-m healthvideo.workflows.dev_loop --once --root "{root.resolve()}"</Arguments>\n'
        f"    <WorkingDirectory>{root.resolve()}</WorkingDirectory>\n"
        "  </Exec></Actions>\n"
        "</Task>\n"
    )

    def fake_run_missing(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1] == "/Create":
            return subprocess.CompletedProcess(argv, 0, "SUCCESS", "")
        if argv[1] == "/Query":
            return subprocess.CompletedProcess(argv, 0, missing_xml, "")
        raise AssertionError(argv)

    res_missing = dev_loop.install_schedule(root, python_exe=venv_py, runner=fake_run_missing)
    assert res_missing["ok"] is False
    assert res_missing["verified"] is False
    assert res_missing["stdout"] == ""
    assert "không tồn tại" in res_missing["stderr"]

    # Case 3: CLI --install-schedule must fail (exit != 0) and must NOT print "Đã cài".
    monkeypatch.setattr(subprocess, "run", fake_run_relative)
    cli_res = CliRunner().invoke(cli_app, ["dev-loop", "--install-schedule", "--root", str(root)])
    assert cli_res.exit_code == 1
    assert "Đã cài" not in cli_res.output
    assert "tương đối" in cli_res.output or "0x80070002" in cli_res.output


def test_parse_real_schtasks_list_and_catch_last_result_minus_2147024894(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = dev_loop.parse_schtasks_list(REAL_BROKEN_SCHTASKS_LIST)
    assert parsed["last_result"] == -2147024894
    assert parsed["executable"] == r".venv\Scripts\pythonw.exe"
    assert parsed["working_dir"] is None
    assert parsed["target_root"] == Path(r"E:\Protect Your Health")

    # End-to-end status & audit on a space-containing tmp root with exact real schtasks output shape.
    root, _venv_py = _make_spaced_venv_root(tmp_path)
    broken_output = REAL_BROKEN_SCHTASKS_LIST.replace(r"E:\Protect Your Health", str(root.resolve()))

    def fake_query(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["schtasks", "/Query", "/TN"]
        return subprocess.CompletedProcess(argv, 0, broken_output, "")

    monkeypatch.setattr(subprocess, "run", fake_query)

    status = dev_loop.get_status(root)
    assert status["schedule_task"]["installed"] is True
    assert status["schedule_task"]["matches_root"] is True
    assert status["schedule_task"]["broken"] is True
    assert status["schedule_task"]["last_result"] == -2147024894
    assert "0x80070002" in status["schedule_task"]["last_result_meaning"]

    formatted = dev_loop.format_status(root)
    assert "Lịch tự động: LỖI -2147024894 không tìm thấy file (0x80070002)" in formatted
    assert "Lịch tự động: bật" not in formatted

    cli_res = CliRunner().invoke(cli_app, ["dev-loop", "--status", "--root", str(root)])
    assert cli_res.exit_code == 0, cli_res.output
    assert "Lịch tự động: LỖI -2147024894 không tìm thấy file (0x80070002)" in cli_res.output

    report = audit.audit_root(root)
    assert not report.ok
    matching = [v for v in report.violations if v.code == audit.CODE_DEV_LOOP_SCHEDULE_BROKEN]
    assert len(matching) == 1
    assert matching[0].code == "audit.dev_loop_schedule_broken"
    assert matching[0].details["last_result"] == -2147024894
    assert matching[0].details["last_result_error"] is True
    assert "0x80070002" in matching[0].summary


@pytest.mark.parametrize(
    ("code", "expect_broken"),
    [
        (0, False),
        (267011, False),  # 0x41303: chưa chạy
        (267009, False),  # 0x41301: đang chạy
        (1, True),
        (-2147024894, True),  # 0x80070002: không tìm thấy file
        (-2147024891, True),  # 0x80070005: từ chối quyền truy cập
        (267014, True),  # 0x41306: bị dừng giữa chừng
    ],
)
def test_status_and_audit_classify_last_result_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    expect_broken: bool,
) -> None:
    root, venv_py = _make_spaced_venv_root(tmp_path)
    cmd = dev_loop.build_schedule_task_command(root, python_exe=venv_py)
    output = _render_schtasks_list(
        task_to_run=cmd,
        last_result=code,
        start_in=str(root.resolve()),
    )

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, output, ""),
    )

    formatted = dev_loop.format_status(root)
    report = audit.audit_root(root)
    broken_violations = [v for v in report.violations if v.code == audit.CODE_DEV_LOOP_SCHEDULE_BROKEN]

    if expect_broken:
        assert f"Lịch tự động: LỖI {code} " in formatted
        assert len(broken_violations) == 1
        assert broken_violations[0].details["last_result"] == code
    else:
        assert "Lịch tự động: LỖI" not in formatted
        assert "Lịch tự động: bật" in formatted
        assert broken_violations == []


def test_status_and_audit_ignore_scheduled_task_targeting_different_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real host task points to E:\Protect Your Health, while we inspect an unrelated workspace tmp_path.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, REAL_BROKEN_SCHTASKS_LIST, ""),
    )

    status = dev_loop.get_status(tmp_path)
    assert status["schedule_task"]["installed"] is True
    assert status["schedule_task"]["matches_root"] is False
    assert status["schedule_task"]["broken"] is False
    assert "Lịch tự động: LỖI" not in dev_loop.format_status(tmp_path)

    report = audit.audit_root(tmp_path)
    assert report.ok, report.violations
