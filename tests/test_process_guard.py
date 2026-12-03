import subprocess

import pytest

from healthvideo.workflows import chat, factory


@pytest.mark.real_process
@pytest.mark.parametrize('argv', [
    [r'C:\Tools\AGY.EXE', '--model', 'example'],
    ['codex', 'exec'],
    ['cmd.exe', '/c', 'claude.cmd --print'],
    '"C:\\Program Files\\Tools\\omniroute.exe" --help',
    ['pythonw.exe', '-m', 'healthvideo.workflows.repair_service'],
    ['pythonw.exe', '-c', 'from healthvideo.cli import app; app()', 'xuong'],
    ['pythonw.exe', '-c', 'from healthvideo.cli import app; app()', 'app', '--port', '8793'],
])
def test_media_permission_still_blocks_agents_and_workers(argv):
    with pytest.raises(pytest.fail.Exception, match='Real process blocked'):
        subprocess.run(argv, check=True)


def test_factory_wake_and_chat_cannot_run_by_default(tmp_path):
    with pytest.raises(pytest.fail.Exception, match='factory.wake_background'):
        factory.wake_background(tmp_path)
    with pytest.raises(pytest.fail.Exception, match='chat.start'):
        chat.start(tmp_path, 'fixture-message')
    assert not (tmp_path / factory.WAKEUP_STAMP_FILE).exists()
