"""Run exactly one factory step for one project, without the background factory.

Usage (from the main checkout): ``$env:PYTHONPATH='src'; .venv\\Scripts\\python.exe tools/run_one_step.py <slug>``

Loads ``.env`` like the CLI, lifts the project's ``paused.yaml`` only for this one step and puts it back.
Other projects in the queue are never touched.
"""

import os
import sys
from pathlib import Path

from healthvideo.env import hide_child_consoles, load_dotenv
from healthvideo.storage.queue import load_queue
from healthvideo.workflows import runner
from healthvideo.workflows.factory_deps import default_run_deps


def main(slug: str) -> None:
    root = Path.cwd()
    if (root / '.env').is_file():
        load_dotenv(root / '.env')
    hide_child_consoles()
    entry = next(e for e in load_queue(root) if e.slug == slug)
    manifest = root / 'projects' / slug / 'project.yaml'
    paused = root / 'topics/logs' / slug / runner.PAUSED_FILE
    held = paused.with_suffix('.held')
    if paused.exists():
        os.replace(paused, held)
    try:
        before = manifest.read_text(encoding='utf-8')
        report = runner.RunReport()
        runner._run_topic(root, default_run_deps(root), entry, report, once=True)
        after = manifest.read_text(encoding='utf-8')
        print('report:', report)
        for label, text in (('before', before), ('after', after)):
            print(label, next(line for line in text.splitlines() if line.startswith('state')))
    finally:
        if held.exists():
            os.replace(held, paused)


if __name__ == '__main__':
    main(sys.argv[1])
