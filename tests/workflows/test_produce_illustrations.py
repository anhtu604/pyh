import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.storyboard import Storyboard
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.tts.silent import SilentTTS
from healthvideo.visuals import illustration as illustration_sources
from healthvideo.visuals.nano_banana import IllustrationProviderBlocked
from healthvideo.workflows import (
    decision,
    doctor_questions,
    incidents,
    produce,
    production_retry,
)
from healthvideo.workflows.gate_review import (
    approve_gate,
    hash_reviewed_artifacts,
    medical_reviewed_paths,
)
from tests.helpers import create_v2_project_fixture
from tests.test_flux import illustration_record
from tests.workflows.test_visual_review import submit


@pytest.fixture
def illustrated_project(tmp_path):
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    root = project / 'revisions/001'
    manifest = read_yaml(root / 'assets/asset-manifest.yaml')
    manifest['assets'].append(illustration_record())
    write_yaml_atomic(root / 'assets/asset-manifest.yaml', manifest)
    board = read_yaml(root / 'storyboard/storyboard.yaml')
    board['scenes'][0]['visual_assets'] = [{'path': 'assets/illustrations/park.png', 'role': 'whiteboard'}]
    write_yaml_atomic(root / 'storyboard/storyboard.yaml', board)
    approve_gate(project, GateKind.MEDICAL, reviewer='doctor', now=datetime(2026, 10, 23, tzinfo=UTC))
    return project


@pytest.fixture(autouse=True)
def fake_contact_sheet(monkeypatch):
    def prepare(root, *, final=False):
        from healthvideo.workflows.visual_review import CANDIDATES

        index = read_yaml(root / CANDIDATES)
        contact = root / 'reviews/visual/contact-sheet.jpg'
        Image.new('RGB', (32, 32)).save(contact)
        sheet = {'path': contact.relative_to(root).as_posix(), 'sha256': sha256_file(contact)}
        if final:
            write_yaml_atomic(root / 'reviews/visual/final-contact-sheets.yaml', {
                'render_sha256': sha256_file(root / 'renders/video.mp4'), 'sheets': [sheet],
            })
            return
        index['contact_sheet'] = sheet
        write_yaml_atomic(root / CANDIDATES, index)
    monkeypatch.setattr(produce, 'prepare_contact_sheet', prepare)


def renderer(argv):
    Path(argv[argv.index('--output') + 1]).write_bytes(b'video')
    return 0


def test_omniroute_account_block_waits_for_doctor(illustrated_project, tmp_path, monkeypatch):
    project = tmp_path / 'projects' / read_yaml(illustrated_project / 'project.yaml')['slug']
    project.parent.mkdir()
    illustrated_project.rename(project)
    rev = project / 'revisions/001'
    reviewed = hash_reviewed_artifacts(medical_reviewed_paths(rev))
    calls = []

    def blocked(prompt, **_kwargs):
        calls.append(prompt)
        raise IllustrationProviderBlocked()

    def no_render(_argv):
        pytest.fail('account block reached rendering')

    monkeypatch.setattr(produce, 'generate_illustration', blocked)
    with pytest.raises(incidents.RuntimeIncidentError, match='cần đổi tài khoản') as stopped:
        produce.produce_project(project, SilentTTS(), no_render, music=False)
    failure = stopped.value.incident
    assert isinstance(stopped.value.__cause__, IllustrationProviderBlocked)
    assert failure.klass == 'doctor_decision'
    assert failure.details == {'requires_doctor': 'account'}
    production_retry.record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, stopped.value)
    question = doctor_questions.open_question(tmp_path, project.name)
    assert question['incident_key'] == failure.key()
    assert 'OmniRoute bị khóa' in question['question']
    assert decision.next_action(tmp_path, project.name).kind == 'ask_doctor'
    assert incidents.preview_decision(tmp_path, project.name, failure).action == 'ask_doctor'
    assert incidents.open_tickets(tmp_path) == []
    assert len(calls) == 1
    assert not (rev / 'assets/illustrations/park.png').exists()
    assert not (rev / 'reviews/visual/candidates.yaml').exists()
    assert hash_reviewed_artifacts(medical_reviewed_paths(rev)) == reviewed

    doctor_questions.answer(tmp_path, project.name, question['id'], 'illustration_account_changed')
    assert production_retry.retry_status(tmp_path, project, WorkflowState.MEDICALLY_APPROVED)['allowed']
    assert incidents.dispatch_decide(tmp_path, project.name, failure).action == 'run'
    assert incidents.preview_decision(tmp_path, project.name, failure).action == 'ask_doctor'


def test_cli_daily_limit_stops_production_before_render(illustrated_project, tmp_path, monkeypatch):
    profiles = tmp_path / 'profiles'
    profiles.mkdir()
    (profiles / 'brand.vi.yaml').write_bytes((illustration_sources.REPO_ROOT / 'profiles/brand.vi.yaml').read_bytes())
    (profiles / 'illustration.yaml').write_text('daily_limit: 1\n', encoding='utf-8')
    provider = illustration_sources.select_provider(tmp_path)
    monkeypatch.setattr(produce, 'select_provider', lambda: provider)
    monkeypatch.setattr(produce, 'generate_illustration', provider.generate_illustration)
    monkeypatch.setattr(illustration_sources.shutil, 'which', lambda name: str(tmp_path / f'{name}.exe'))
    calls = []

    def run(argv, *, cwd, **options):
        calls.append(Path(argv[0]).stem)
        Image.new('RGB', (168, 96), 'teal').save(cwd / illustration_sources.IMAGE_FILENAME)
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(illustration_sources, 'run_bounded', run)
    rev = illustrated_project / 'revisions/001'
    reviewed = hash_reviewed_artifacts(medical_reviewed_paths(rev))
    with pytest.raises(incidents.RuntimeIncidentError, match='agy_cli.*trần 1') as stopped:
        produce.produce_project(
            illustrated_project, SilentTTS(), lambda _: pytest.fail('daily limit reached render'), music=False,
        )
    assert stopped.value.incident.code == incidents.ILLUSTRATION_DAILY_LIMIT_CODE
    assert calls == ['agy']
    assert not (rev / 'assets/illustrations/park.png').exists()
    assert not (rev / 'reviews/visual/candidates.yaml').exists()
    assert hash_reviewed_artifacts(medical_reviewed_paths(rev)) == reviewed


@pytest.mark.parametrize('music', [True, False])
def test_illustration_license_recorded(illustrated_project, music, monkeypatch):
    def generate(prompt, *, out, width, height, seed):
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (width, height), 'green').save(out)
        provider = illustration_sources.select_provider()
        out.with_suffix('.flux.json').write_text(json.dumps({
            'recipe_sha256': provider.illustration_recipe_hash(prompt, width, height, seed),
            'sha256': sha256_file(out), 'seed': seed, 'model_id': 'gpt-6.2-sol', 'provider': 'codex_cli',
        }), encoding='utf-8')
        return out

    monkeypatch.setattr(produce, 'generate_illustration', generate, raising=False)
    root = illustrated_project / 'revisions/001'
    before = hash_reviewed_artifacts(medical_reviewed_paths(root))
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=music)
    entries = read_yaml(root / 'renders/license-ledger.yaml')['entries']
    illustration = next(entry for entry in entries if entry['source'] == 'generated:gpt-6.2-sol')
    assert illustration['license'] == 'Chưa xác minh'
    receipt = json.loads((root / illustration['path']).with_suffix('.flux.json').read_text(encoding='utf-8'))
    assert receipt['model_id'] == 'gpt-6.2-sol' and receipt['provider'] == 'codex_cli'
    assert receipt['sha256'] == illustration['sha256']
    assert illustration['sha256'] == sha256_file(root / illustration['path'])
    assert illustration['sha256'] == sha256_file(root / 'renders' / illustration['path'])
    index = read_yaml(root / 'reviews/visual/candidates.yaml')
    assert {row['model_id'] for row in index['assets'][0]['candidates']} == {'gpt-6.2-sol'}
    assert len(entries) == (2 if music else 1)
    assert before == hash_reviewed_artifacts(medical_reviewed_paths(root))
    submit(root)
    produce.produce_project(illustrated_project, SilentTTS(), renderer, music=music)
    final_sheets = read_yaml(root / 'reviews/visual/final-contact-sheets.yaml')
    assert final_sheets['render_sha256'] == sha256_file(root / 'renders/video.mp4')
    # Both generated provenance and staged PNG bytes must be verified on reuse.
    produce.produce_project(illustrated_project, SilentTTS(), lambda _: pytest.fail('cache missed'), music=music)
    from tests.helpers import submit_video_fixture

    submit_video_fixture(illustrated_project)
    (root / 'renders/license-ledger.yaml').write_text('tampered')
    with pytest.raises(ValueError, match='medically_approved'):
        produce.produce_project(illustrated_project, SilentTTS(), renderer, music=music)


def test_produce_generates_missing_illustration_once(illustrated_project, monkeypatch):
    calls = []

    def generate(prompt, *, out, width, height, seed):
        calls.append((prompt, width, height, seed))
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (width, height), 'green').save(out)
        return out

    monkeypatch.setattr(produce, 'generate_illustration', generate, raising=False)
    class Voice(SilentTTS):
        def synthesize(self, request, out):
            assert len(calls) == 3, 'All three FLUX candidates must finish before TTS'
            return super().synthesize(request, out)

    produce.produce_project(illustrated_project, Voice(), renderer)
    produce.produce_project(illustrated_project, Voice(), lambda _: pytest.fail('render repeated'))
    assert calls == [('A park without lettering', 1080, 1920, seed) for seed in (42, 43, 44)]
    assert read_yaml(illustrated_project / 'project.yaml')['state'] == 'production_in_progress'
    assert Image.open(illustrated_project / 'revisions/001/assets/illustrations/park.png').size == (1080, 1920)


def test_illustration_dry_run_does_not_generate(illustrated_project, monkeypatch):
    monkeypatch.setattr(produce, 'generate_illustration', lambda *a, **k: pytest.fail('dry run used GPU'), raising=False)
    produce.produce_project(illustrated_project, SilentTTS(), renderer, dry_run=True)
    assert not (illustrated_project / 'revisions/001/assets/illustrations/park.png').exists()


def test_illustration_failure_keeps_medical_approval(illustrated_project, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('FLUX generation failed: CUDA out of memory')

    monkeypatch.setattr(produce, 'generate_illustration', fail, raising=False)
    with pytest.raises(RuntimeError, match='FLUX.*CUDA out of memory'):
        produce.produce_project(illustrated_project, SilentTTS(), renderer)
    assert read_yaml(illustrated_project / 'project.yaml')['state'] == 'medically_approved'
    assert not (illustrated_project / 'revisions/001/renders/video.mp4').exists()


def test_illustration_recipe_and_normalized_reference_control_reuse(tmp_path, monkeypatch):
    calls = []

    def generate(prompt, *, out, width, height, seed):
        calls.append(prompt)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (width, height), 'green' if len(calls) == 1 else 'blue').save(out)
        return out

    monkeypatch.setattr(produce, 'generate_illustration', generate)
    recipe = illustration_record()
    board = Storyboard.model_validate({'title': 'Park', 'scenes': [{
        'id': 'S01', 'start_frame': 0, 'duration_frames': 90, 'narration': 'Park',
        'visual': 'whiteboard', "on_screen_text": "Synthetic illustration.", 'visual_assets': [
            {'path': 'assets/illustrations/./park.png', 'role': 'whiteboard'}],
    }]})
    manifest = AssetManifest.model_validate({'assets': [recipe]})
    rights = produce._prepare_illustrations(tmp_path, board, manifest, generate=True)
    assert len(rights) == 1
    assert Image.open(tmp_path / recipe['path']).getpixel((0, 0)) == (0, 128, 0)
    produce._prepare_illustrations(tmp_path, board, manifest, generate=True)
    assert calls == ['A park without lettering'] * 3
    recipe['prompt'] = 'A different park'
    changed = AssetManifest.model_validate({'assets': [recipe]})
    produce._prepare_illustrations(tmp_path, board, changed, generate=True)
    assert calls == ['A park without lettering'] * 3 + ['A different park'] * 3
    assert Image.open(tmp_path / recipe['path']).getpixel((0, 0)) == (0, 0, 255)


def test_produce_restores_locked_illustrations_and_fails_closed_before_flux(tmp_path, monkeypatch):
    """Produce recovers locked candidate/imported PNG before FLUX, or aborts 0s GPU without touching approvals."""
    project = create_v2_project_fixture(tmp_path, state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    root = project / 'revisions/001'
    cand2 = root / 'reviews/visual/asset-00/round-0/candidate-2.png'
    cand2.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (1080, 1920), 'green').save(cand2)
    locked_sha = sha256_file(cand2)

    # Start medically approved with valid green image on disk, then simulate buggy overwrite before produce.
    wrong = root / 'assets/illustrations/park.png'
    wrong.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (1080, 1920), 'green').save(wrong)

    manifest_data = read_yaml(root / 'assets/asset-manifest.yaml')
    manifest_data['assets'].append({**illustration_record(), 'sha256': locked_sha})
    write_yaml_atomic(root / 'assets/asset-manifest.yaml', manifest_data)
    board = read_yaml(root / 'storyboard/storyboard.yaml')
    board['scenes'][0]['visual_assets'] = [{'path': 'assets/illustrations/park.png', 'role': 'whiteboard'}]
    write_yaml_atomic(root / 'storyboard/storyboard.yaml', board)
    approve_gate(project, GateKind.MEDICAL, reviewer='doctor', now=datetime(2026, 10, 23, tzinfo=UTC))
    Image.new('RGB', (1080, 1920), 'red').save(wrong)

    monkeypatch.setattr(
        produce,
        'generate_illustration',
        lambda *a, **k: pytest.fail('FLUX must not run for locked assets'),
        raising=False,
    )
    out = produce.produce_project(project, SilentTTS(), renderer, music=False)
    assert out.is_file()
    assert sha256_file(wrong) == locked_sha

    # Corrupt working copy AND remove candidate-2 under valid medical approval -> fails BEFORE FLUX/TTS.
    proj_meta = read_yaml(project / 'project.yaml')
    proj_meta['state'] = WorkflowState.MEDICALLY_APPROVED.value
    write_yaml_atomic(project / 'project.yaml', proj_meta)
    Image.new('RGB', (1080, 1920), 'red').save(wrong)
    cand2.unlink()
    approval_before = (root / 'reviews/medical-approval.yaml').read_bytes()
    manifest_before = (root / 'assets/asset-manifest.yaml').read_bytes()

    with pytest.raises(ValueError, match='Generated illustration sha256 mismatch: assets/illustrations/park.png'):
        produce.produce_project(project, SilentTTS(), renderer, music=False)
    assert (root / 'reviews/medical-approval.yaml').read_bytes() == approval_before
    assert (root / 'assets/asset-manifest.yaml').read_bytes() == manifest_before
