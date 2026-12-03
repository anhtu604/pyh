"""Compatibility and lifetime of persisted dispatch instructions."""

import re
from pathlib import Path

import yaml

from healthvideo.storage.files import canonical_json_hash, read_yaml
from healthvideo.workflows import holds, incidents, production_retry

VERSION = 1
_LEGACY_LOCATION = re.compile(r"\b(?:(?:S|CL|L|N)\d+|OUTRO)\b")


def _observed_hash(project: Path, failure: incidents.Incident, visual_candidates: bool) -> str:
    target = production_retry._target_hash(project, failure)
    if not visual_candidates:
        return target
    candidates = project / 'revisions' / failure.revision / 'reviews/visual/candidates.yaml'
    return canonical_json_hash([target, read_yaml(candidates) if candidates.is_file() else None])


def binding(project: Path, failure: incidents.Incident) -> dict:
    visual_candidates = failure.code == 'needs_asset.visual_exhausted'
    return {
        'incident_key': failure.key(),
        'observed_hash': _observed_hash(project, failure, visual_candidates),
        **({'visual_candidates': True} if visual_candidates else {}),
        'target': {
            key: value for key, value in vars(failure.target).items() if value is not None
        },
    }


def current(data: dict, project: Path, revision: str, *, verify_input: bool = True) -> bool:
    if not isinstance(data, dict) or data.get('revision') != revision:
        return False
    version = data.get('guidance_version')
    if version is None:
        # Already scoped records and explicit doctor decisions are still actionable.
        brief = str(data.get('brief') or '')
        legacy = incidents.legacy_incident(brief).guidance_target
        return bool(data.get('target') or data.get('scenes') or data.get('question_id')
                    or data.get('step') in {'script_review', 'visual_review', 'product_review'}
                    or _LEGACY_LOCATION.search(brief)
                    or (legacy and legacy.file and legacy.file != 'storyboard/storyboard.yaml'
                        and legacy.file in brief))
    if version != VERSION:
        return False
    origin = data.get('origin')
    if verify_input and origin:
        repair = holds.read_repair(holds.path_for(project.parent.parent, project.name))
        if repair.get('incident_key') == origin['incident_key'] and repair.get('phase') == 'validated':
            return False
        failure = incidents.Incident(
            revision, data['step'], 'guidance', incidents.Target(**origin['target']), '', 'deterministic_data',
        )
        return origin['observed_hash'] == _observed_hash(project, failure, origin.get('visual_candidates', False))
    return True


def read(
    path: Path,
    project: Path,
    revision: str,
    *,
    verify_input: bool = True,
    prune_other_revision: bool = False,
) -> dict | None:
    try:
        data = read_yaml(path)
        if prune_other_revision and isinstance(data, dict) and data.get('revision') != revision:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return data if current(data, project, revision, verify_input=verify_input) else None
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
        return None
