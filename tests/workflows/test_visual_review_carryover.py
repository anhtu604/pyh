"""Regression tests for visual-review selection carryover across index rebuilds and report archiving.

# PYH-001 2026-12-12:
# - Reproduces 09:02->09:23 (and earlier 12-07 09:52, 12-11 07:51, 19:33, 22:02):
#   accepted `select` decisions were lost when `_consume_report` raised
#   `ReviewBudgetExhausted` before persisting `candidates.yaml` / archiving `review-NN.yaml`,
#   or when `ensure_candidates` (`recipes_changed`) / `queue_ticket_replacements` archived an
#   unprocessed `visual-review.yaml` to `stale-review-*.yaml` without carrying over valid
#   `select` decisions, or when `_asset_scene_signature` invalidated selections on timing-only
#   edits (`duration_frames`, shot/action/text_window `start`/`end`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from healthvideo.domain.asset_manifest import AssetManifest
from healthvideo.domain.format_profile import FORMAT_SPECS
from healthvideo.domain.storyboard import Storyboard
from healthvideo.render.input import with_shot_illustrations
from healthvideo.storage.files import read_yaml, sha256_file, write_yaml_atomic
from healthvideo.workflows import review_budget, visual_review
from tests.test_flux import illustration_record


def _solid_png(prompt: str, *, out: Path, width: int, height: int, seed: int) -> Path:
    del prompt
    out.parent.mkdir(parents=True, exist_ok=True)
    color = ((seed * 37) % 240 + 10, (seed * 73) % 240 + 10, (seed * 19) % 240 + 10)
    Image.new('RGB', (width, height), color).save(out, format='PNG')
    return out


def _attach_contact_sheets(root: Path, count: int = 2) -> list[dict[str, str]]:
    index = read_yaml(root / visual_review.CANDIDATES)
    sheets = []
    for i in range(1, count + 1):
        sheet = root / f'reviews/visual/contact-sheet-{i:03d}.jpg'
        sheet.parent.mkdir(parents=True, exist_ok=True)
        sheet.write_bytes(f'synthetic contact sheet {i} for {sha256_file(root / visual_review.CANDIDATES)}'.encode())
        sheets.append({'path': sheet.relative_to(root).as_posix(), 'sha256': sha256_file(sheet)})
    index['contact_sheet'] = sheets[0]
    index['contact_sheets'] = sheets
    write_yaml_atomic(root / visual_review.CANDIDATES, index)
    return sheets


def _r5_scene(
    scene_id: str,
    line_id: str,
    asset_path: str,
    *,
    start_frame: int,
    duration_frames: int,
    narration: str,
    takeaway: str,
    split_phrase: str,
    action_end_phrase: str | None = None,
    clip_only: str | None = None,
) -> dict:
    """Build a PYH-001-shaped R5 illustrated scene with shot/action/text_window anchors."""
    act_end = (
        {'kind': 'phrase', 'line_id': line_id, 'phrase': action_end_phrase}
        if action_end_phrase
        else {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase}
    )
    scene = {
        'id': scene_id,
        'start_frame': 0 if clip_only else start_frame,
        'duration_frames': duration_frames,
        'narration': narration,
        'script_line_id': line_id,
        'claim_id': 'C11',
        'visual': 'whiteboard',
        'on_screen_text': takeaway,
        'visual_assets': [{'path': asset_path, 'role': 'whiteboard'}],
        'shots': [
            {
                'id': f'{scene_id}_SH01',
                'kind': 'story',
                'tier': None,
                'component': 'StoryShot',
                'asset_paths': [asset_path],
                'question_ids': ['Q1'],
                'start': {'kind': 'scene_start', 'line_id': None, 'phrase': None},
                'end': {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase},
                'actions': [
                    {
                        'actor': f'actor_{scene_id.lower()}',
                        'compartment': 'panel_left',
                        'change': 'show_context',
                        'outcome': 'clarify_point',
                        'start': {'kind': 'scene_start', 'line_id': None, 'phrase': None},
                        'end': act_end,
                    }
                ],
                'text_windows': [
                    {
                        'kind': 'takeaway',
                        'text': takeaway,
                        'start': {'kind': 'scene_start', 'line_id': None, 'phrase': None},
                        'end': {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase},
                        'claim_ids': ['C11'],
                        'exception_reason': None,
                    }
                ],
                'long_shot_reason': None,
            },
            {
                'id': f'{scene_id}_SH02',
                'kind': 'story',
                'tier': None,
                'component': 'TakeawayCard',
                'asset_paths': [asset_path],
                'question_ids': ['Q1'],
                'start': {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase},
                'end': {'kind': 'scene_end', 'line_id': None, 'phrase': None},
                'actions': [
                    {
                        'actor': f'actor_{scene_id.lower()}',
                        'compartment': 'panel_right',
                        'change': 'summarize_point',
                        'outcome': 'reinforce_message',
                        'start': {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase},
                        'end': {'kind': 'scene_end', 'line_id': None, 'phrase': None},
                    }
                ],
                'text_windows': [
                    {
                        'kind': 'label',
                        'text': takeaway,
                        'start': {'kind': 'phrase', 'line_id': line_id, 'phrase': split_phrase},
                        'end': {'kind': 'scene_end', 'line_id': None, 'phrase': None},
                        'claim_ids': ['C11'],
                        'exception_reason': None,
                    }
                ],
                'long_shot_reason': None,
            },
        ],
    }
    if clip_only:
        scene['clip_only'] = clip_only
    else:
        scene['chapter_id'] = 'CH01'
    return scene


def _pyh001_fixture_board_and_manifest(
    *,
    replace_four_rejected: bool = False,
    shift_timing_on_unchanged: bool = False,
) -> tuple[Storyboard, AssetManifest]:
    """PYH-001 2026-12-12 shape: 10 scenes / 9 assets (S01+S52 share rice-bowl-table.png;
    S25, S31, S35, S41 are the 4 rejected assets replaced by storyboard_director)."""
    s25_path = (
        'assets/illustrations/s25-scale-needle-tape.png'
        if replace_four_rejected
        else 'assets/illustrations/scale-and-tape-measure.png'
    )
    s31_path = (
        'assets/illustrations/s31-two-reviews-overlap-outcomes.png'
        if replace_four_rejected
        else 'assets/illustrations/s31-two-reviews-side-by-side.png'
    )
    s35_path = (
        'assets/illustrations/s35-protein-portion-counseling-desk.png'
        if replace_four_rejected
        else 'assets/illustrations/dietitian-review-desk.png'
    )
    s41_path = (
        'assets/illustrations/s41-unfinished-meal-symptom-notebook.png'
        if replace_four_rejected
        else 'assets/illustrations/underfed-patient-table.png'
    )

    assets = [
        {'path': 'assets/illustrations/rice-bowl-table.png', 'prompt': 'Brown rice bowl and sesame salt on table', 'seed': 42011},
        {'path': 'assets/illustrations/balanced-meal-desk.png', 'prompt': 'Balanced meal plate on table', 'seed': 42021},
        {'path': 'assets/illustrations/s05-clinical-evidence-desk.png', 'prompt': 'Clinical study evidence desk', 'seed': 52005},
        {'path': 'assets/illustrations/evidence-balance-scale.png', 'prompt': 'Two-pan evidence balance scale', 'seed': 42031},
        {'path': 'assets/illustrations/s30-study-limitation-card.png', 'prompt': 'Study design checklist folders', 'seed': 52030},
        {
            'path': s25_path,
            'prompt': 'Bathroom scale with clear pointer needle and coiled tape measure' if replace_four_rejected else 'Bathroom scale and tape measure',
            'seed': 52225 if replace_four_rejected else 42081,
        },
        {
            'path': s31_path,
            'prompt': 'Two open review folders sharing central overlap cards and two distinct outcomes' if replace_four_rejected else 'Two folders side by side with ribbon',
            'seed': 52231 if replace_four_rejected else 52031,
        },
        {
            'path': s35_path,
            'prompt': 'Top-down protein counseling desk with meal box and blank card, no hands' if replace_four_rejected else 'Dietitian counseling desk with person',
            'seed': 52235 if replace_four_rejected else 42101,
        },
        {
            'path': s41_path,
            'prompt': 'Tabletop warm porridge bowl beside open symptom notebook, no hands' if replace_four_rejected else 'Patient table with unfinished meal',
            'seed': 52241 if replace_four_rejected else 42041,
        },
    ]

    manifest_records = [
        {
            **illustration_record(),
            'path': row['path'],
            'prompt': row['prompt'],
            'seed': row['seed'],
        }
        for row in assets
    ]
    manifest = AssetManifest.model_validate({'assets': manifest_records})

    # When shift_timing_on_unchanged=True, mutate duration_frames and shot/action/text_window
    # start/end anchors on S01 and S06 WITHOUT changing narration, text, visual, or asset recipe.
    s01_dur = 470 if shift_timing_on_unchanged else 434
    s01_split = 'Khoan tự cắt' if shift_timing_on_unchanged else 'lời hứa chỉ'
    s01_act_end = 'cắt cơm là' if shift_timing_on_unchanged else 'lời hứa chỉ'
    s06_dur = 395 if shift_timing_on_unchanged else 360
    s06_split = 'chưa có bằng chứng' if shift_timing_on_unchanged else 'gạo lứt muối mè'

    scenes = [
        _r5_scene(
            'S01', 'N01', 'assets/illustrations/rice-bowl-table.png',
            start_frame=0, duration_frames=s01_dur,
            narration='Bớt một bát cơm, khối u có chịu ngồi đói? Nghe lời hứa chỉ ăn gạo lứt muối mè, cắt cơm là mỗi nó chịu trận. Khoan tự cắt khẩu phần nhé bạn.',
            takeaway='Bớt bát cơm, u có đói một mình?',
            split_phrase=s01_split,
            action_end_phrase=s01_act_end,
        ),
        _r5_scene(
            'S02', 'N02', 'assets/illustrations/balanced-meal-desk.png',
            start_frame=s01_dur, duration_frames=320,
            narration='Vì sao người bệnh có thể mất cơ và ngay bữa tới bạn nên hỏi gì để biết mình đang ăn đủ.',
            takeaway='Giữ khối cơ từ bữa ăn hằng ngày',
            split_phrase='ngay bữa tới',
        ),
        _r5_scene(
            'S05', 'N05', 'assets/illustrations/s05-clinical-evidence-desk.png',
            start_frame=s01_dur + 320, duration_frames=340,
            narration='Sinh lý tạo đường chưa trả lời được chuyện một cách ăn có giúp điều trị ung thư hay không.',
            takeaway='Sinh lý tạo đường chưa đủ kết luận điều trị',
            split_phrase='một cách ăn',
        ),
        _r5_scene(
            'S06', 'N06', 'assets/illustrations/evidence-balance-scale.png',
            start_frame=s01_dur + 660, duration_frames=s06_dur,
            narration='Với khẩu phần gạo lứt muối mè hà khắc kéo dài, đến giờ vẫn chưa có bằng chứng chữa khỏi ung thư.',
            takeaway='Chưa có bằng chứng chữa khỏi ung thư',
            split_phrase=s06_split,
        ),
        _r5_scene(
            'S25', 'N25', s25_path,
            start_frame=s01_dur + 660 + s06_dur, duration_frames=487,
            narration='Đúng là có thay đổi cân nặng và chuyển hóa, nhưng điều đó chưa chứng minh khối u bị tiêu diệt.',
            takeaway='Cân nặng đổi chưa chứng minh diệt u',
            split_phrase='nhưng điều đó',
        ),
        _r5_scene(
            'S30', 'N30', 'assets/illustrations/s30-study-limitation-card.png',
            start_frame=s01_dur + 1147 + s06_dur, duration_frames=310,
            narration='Cỡ mẫu còn nhỏ và thời gian theo dõi ngắn nên chưa thể suy rộng cho mọi người bệnh.',
            takeaway='Cỡ mẫu nhỏ, theo dõi ngắn',
            split_phrase='chưa thể suy rộng',
        ),
        _r5_scene(
            'S31', 'N31', s31_path,
            start_frame=s01_dur + 1457 + s06_dur, duration_frames=573,
            narration='Hai bài tổng quan có thể dùng chung một số nghiên cứu gốc, nhưng đo hai thứ khác nhau.',
            takeaway='Hai tổng quan đo hai kết cục khác nhau',
            split_phrase='nhưng đo hai thứ',
        ),
        _r5_scene(
            'S35', 'N35', s35_path,
            start_frame=s01_dur + 2030 + s06_dur, duration_frames=360,
            narration='Hướng dẫn dinh dưỡng đề nghị tính đủ năng lượng và đạm cá thể hóa theo từng người bệnh.',
            takeaway='Đủ năng lượng và đạm theo cá thể',
            split_phrase='cá thể hóa',
        ),
        _r5_scene(
            'S41', 'N41', s41_path,
            start_frame=s01_dur + 2390 + s06_dur, duration_frames=350,
            narration='Khi người bệnh ăn kém hoặc mệt mỏi kéo dài, cần báo sớm đội chăm sóc để đánh giá dinh dưỡng.',
            takeaway='Báo sớm khi ăn kém hoặc sụt cân',
            split_phrase='cần báo sớm',
        ),
        _r5_scene(
            'S52', 'N52', 'assets/illustrations/rice-bowl-table.png',
            start_frame=0, duration_frames=180,
            narration='Chỉ ăn gạo lứt muối mè thì khối u có chịu ngồi đói một mình không? Xem phần giải thích nhé.',
            takeaway='Gạo lứt muối mè có bỏ đói ung thư?',
            split_phrase='Xem phần giải thích',
            clip_only='CL01',
        ),
    ]

    board = Storyboard.model_validate(
        {
            'title': 'Gạo lứt muối mè có bỏ đói ung thư?',
            'format_profile': 'youtube_long',
            'quality_profile': 'r5_v1',
            'chapters': [{'id': 'CH01', 'title': 'Gạo lứt muối mè và suy mòn'}],
            'r5_contract': {
                'questions': [
                    {'id': 'Q1', 'text': 'Gạo lứt muối mè có bỏ đói ung thư không?', 'hook_line_id': 'N01', 'answer_line_ids': ['N06']},
                    {'id': 'Q2', 'text': 'Nên trao đổi gì với đội chăm sóc?', 'hook_line_id': 'N02', 'answer_line_ids': ['N41']},
                ],
                'blocks': [
                    {
                        'id': 'B1',
                        'line_ids': ['N01', 'N02', 'N05', 'N06', 'N25', 'N30', 'N31', 'N35', 'N41', 'N52'],
                        'question_ids': ['Q1', 'Q2'],
                        'takeaway_line_id': 'N06',
                        'professional_update': True,
                    }
                ],
            },
            'scenes': scenes,
        },
        context={'allow_legacy_render_parity': True},
    )
    return with_shot_illustrations(board, manifest), manifest


def _seed_budget_5_of_6(rev: Path) -> None:
    """Seed PYH-001 2026-12-12 09:02 state: 3 base + 3 auto grants = limit 6, 5 failed rounds used."""
    events = [
        {
            'event_id': f'prior-fail-{i}',
            'consumed_at': f'2026-12-11T1{i}:00:00+00:00',
            'report_sha256': f'{i + 1:064x}',
            'input_sha256': f'{i + 10:064x}',
            'recorded_result': {'passed': False, 'issues': [{'issue_id': f'prior-issue-{i}', 'scene': 'S02'}]},
            'evidence': {'outcome': 'reported', 'passed': False, 'issues': [{'issue_id': f'prior-issue-{i}', 'scene': 'S02'}]},
        }
        for i in range(5)
    ]
    grants = [
        {
            'grant_id': f'auto:visual:prior:{used}',
            'extra_rounds': 1,
            'source': 'auto',
            'issue_key': f'prior-key-{used}',
            'at_used': used,
            'granted_at': f'2026-12-11T1{used}:05:00+00:00',
        }
        for used in (3, 4, 5)
    ]
    write_yaml_atomic(rev / review_budget.LEDGER, {
        'version': 1,
        'stages': {'visual': events},
        'grants': {'visual': grants},
    })


def _submit_round_select_n_reject_4(
    rev: Path,
    *,
    event_id: str,
    rejected_scenes: set[str],
    bind_budget: bool = True,
) -> Path:
    index = read_yaml(rev / visual_review.CANDIDATES)
    sheets = _attach_contact_sheets(rev)
    index = read_yaml(rev / visual_review.CANDIDATES)
    inspected = [s['path'] for s in sheets]
    scene_rows = []
    for asset in index['assets']:
        for cand in asset['candidates']:
            inspected.append(cand['path'])
        pick = asset['candidates'][-1]['path']
        is_rejected = any(sc in rejected_scenes for sc in asset['scenes'])
        for sc in asset['scenes']:
            if is_rejected:
                scene_rows.append({
                    'scene': sc,
                    'decision': 'reject',
                    'selected': None,
                    'reason': f'Lỗi bố cục ở {sc}, cần thay hình rõ nghĩa hơn.',
                    'layout_issues': [f'{sc}: lỗi hình minh họa cần thay mới'],
                    'style_issues': ['style_anatomy_defect: chi tiết lỗi cần sửa'],
                    'new_prompt': f'Clean flat 2D Style A replacement for {sc}, no hands, no text',
                })
            else:
                scene_rows.append({
                    'scene': sc,
                    'decision': 'select',
                    'selected': pick,
                    'mascot_pose': 'explain',
                    'reason': f'Ảnh {pick} sạch, khớp lời đọc cảnh {sc}.',
                    'layout_issues': [],
                    'style_issues': [],
                    'new_prompt': None,
                })
    report_path = rev / visual_review.REPORT
    write_yaml_atomic(report_path, {
        'candidate_index_sha256': sha256_file(rev / visual_review.CANDIDATES),
        'inspected_images': inspected,
        'scenes': scene_rows,
    })
    if bind_budget and review_budget.enabled(rev):
        review_budget.consume_review_budget(rev, 'visual', event_id)
        review_budget.finish_attempt(
            rev, 'visual', event_id, outcome='reported', detail=f'{event_id}.log', report=report_path,
        )
    return report_path


def test_pyh001_budget_exhausted_select_carryover_and_timing_change(tmp_path: Path) -> None:
    """PYH-001 2026-12-12: 09:02 report selects N scenes & rejects 4 while hitting 6/6 visual budget.
    After auto-grant + storyboard swaps ONLY those 4 recipes (and tweaks duration_frames/shot anchors
    on S01 & S06), only the 4 replaced assets stay pending; next review only opens those 4 + sheets."""
    rev = tmp_path / 'rev004'
    rev.mkdir()
    write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_profile': 'r5_v1'})
    pre_board, pre_manifest = _pyh001_fixture_board_and_manifest(
        replace_four_rejected=False, shift_timing_on_unchanged=False,
    )
    _seed_budget_5_of_6(rev)

    # Initial candidate generation for all 9 assets.
    initial = visual_review.ensure_candidates(rev, pre_board, pre_manifest, generate=_solid_png)
    assert len(initial['assets']) == 9

    # Round ev-13: selects 6 scenes (5 assets incl. shared S01+S52), rejects 4 scenes (S25, S31, S35, S41).
    rejected_scenes = {'S25', 'S31', 'S35', 'S41'}
    _submit_round_select_n_reject_4(rev, event_id='ev-13', rejected_scenes=rejected_scenes)
    expected_selected = {
        asset['path']: asset['candidates'][-1]['path']
        for asset in initial['assets']
        if not any(sc in rejected_scenes for sc in asset['scenes'])
    }
    assert len(expected_selected) == 5

    # Step 1 (09:02:21): produce consumes ev-13 -> hits 6/6 exhausted, MUST still persist the 5 selects!
    with pytest.raises(review_budget.ReviewBudgetExhausted):
        visual_review.ensure_candidates(rev, pre_board, pre_manifest, generate=_solid_png)

    status_6 = review_budget.review_budget_status(rev, 'visual')
    assert (status_6['used'], status_6['limit'], status_6['exhausted']) == (6, 6, True)
    assert (rev / 'reviews/visual/review-00.yaml').is_file()

    after_exhaust = read_yaml(rev / visual_review.CANDIDATES)
    after_exhaust_by_path = {a['path']: a for a in after_exhaust['assets']}
    for asset_path, chosen in expected_selected.items():
        assert after_exhaust_by_path[asset_path]['selected'] == chosen, (
            f'Accepted selection for {asset_path} was lost when hitting 6/6 budget'
        )
    for asset in after_exhaust['assets']:
        if asset['path'] not in expected_selected:
            assert asset['selected'] is None

    # Step 2 (09:03:48 + 09:10:16 + 09:23:16): auto-grant 6/7, storyboard replaces ONLY the 4 rejected
    # recipes AND changes duration_frames + shot/action/text_window start/end on S01 and S06.
    review_budget.grant_extra_round(
        rev, 'visual', source='auto', issue_key='pyh001-four-scenes', grant_id='auto:visual:pyh001:6', expected_used=6,
    )
    post_board, post_manifest = _pyh001_fixture_board_and_manifest(
        replace_four_rejected=True, shift_timing_on_unchanged=True,
    )
    gen_calls: list[Path] = []

    def tracking_gen(prompt: str, *, out: Path, width: int, height: int, seed: int) -> Path:
        gen_calls.append(out)
        return _solid_png(prompt, out=out, width=width, height=height, seed=seed)

    rebuilt = visual_review.ensure_candidates(rev, post_board, post_manifest, generate=tracking_gen)
    # Only the 4 replaced assets generate new candidates (default CLI draws 1 each = 4 draws).
    assert len(gen_calls) == 4

    pending_assets = [a for a in rebuilt['assets'] if not a.get('selected') and not a.get('fallback')]
    pending_scenes = sorted(sc for a in pending_assets for sc in a['scenes'])
    assert pending_scenes == ['S25', 'S31', 'S35', 'S41']

    rebuilt_by_path = {a['path']: a for a in rebuilt['assets']}
    for asset_path, chosen in expected_selected.items():
        assert rebuilt_by_path[asset_path]['selected'] == chosen
        assert sha256_file(rev / asset_path) == sha256_file(rev / chosen)

    # Step 3 (09:23:33): Next visual review ONLY needs to inspect the 4 pending assets + contact sheets!
    sheets = _attach_contact_sheets(rev)
    only_four_images = [c['path'] for a in pending_assets for c in a['candidates']] + [s['path'] for s in sheets]
    only_four_rows = [
        {
            'scene': a['scenes'][0],
            'decision': 'select',
            'selected': a['candidates'][0]['path'],
            'mascot_pose': 'point_up',
            'reason': f"Ảnh mới cho {a['scenes'][0]} đạt chuẩn Style A và khớp lời đọc.",
            'layout_issues': [],
            'style_issues': [],
            'new_prompt': None,
        }
        for a in pending_assets
    ]
    final_report = rev / visual_review.REPORT
    write_yaml_atomic(final_report, {
        'candidate_index_sha256': sha256_file(rev / visual_review.CANDIDATES),
        'inspected_images': only_four_images,
        'scenes': only_four_rows,
    })
    review_budget.consume_review_budget(rev, 'visual', 'ev-14')
    review_budget.finish_attempt(rev, 'visual', 'ev-14', outcome='reported', detail='ev-14.log', report=final_report)

    final_index = visual_review.ensure_candidates(
        rev, post_board, post_manifest,
        generate=lambda *a, **k: pytest.fail('must not regenerate when final 4 are selected'),
    )
    assert visual_review.review_complete(rev) is True
    assert all(a.get('selected') for a in final_index['assets'])
    final_by_path = {a['path']: a for a in final_index['assets']}
    for asset_path, chosen in expected_selected.items():
        assert final_by_path[asset_path]['selected'] == chosen


def test_unprocessed_report_selects_survive_recipes_changed_and_archived_prior(tmp_path: Path) -> None:
    """PYH-001 2026-12-12 (also 2026-12-11 07:51 stale-review-2ffc1d7e): if a valid reserved
    report was never consumed before recipes changed (and even if produce archived candidates.yaml
    into archived_prior), its accepted `select` decisions MUST carry over before archiving to stale."""
    for use_archived_prior in (False, True):
        rev = tmp_path / f'case-{int(use_archived_prior)}'
        rev.mkdir()
        write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_profile': 'r5_v1'})
        pre_board, pre_manifest = _pyh001_fixture_board_and_manifest(
            replace_four_rejected=False, shift_timing_on_unchanged=False,
        )
        initial = visual_review.ensure_candidates(rev, pre_board, pre_manifest, generate=_solid_png)
        rejected_scenes = {'S25', 'S31', 'S35', 'S41'}
        _submit_round_select_n_reject_4(rev, event_id='ev-unconsumed', rejected_scenes=rejected_scenes)
        expected_selected = {
            asset['path']: asset['candidates'][-1]['path']
            for asset in initial['assets']
            if not any(sc in rejected_scenes for sc in asset['scenes'])
        }

        archived_prior = None
        if use_archived_prior:
            cand_path = rev / visual_review.CANDIDATES
            archived_prior = read_yaml(cand_path)
            digest = sha256_file(cand_path)
            arc_dir = rev / 'reviews/visual/archive'
            arc_dir.mkdir(parents=True, exist_ok=True)
            cand_path.replace(arc_dir / f'candidates-{digest[:12]}.yaml')

        # Storyboard changes ONLY the 4 rejected recipes + timing on S01 & S06 before report was consumed.
        post_board, post_manifest = _pyh001_fixture_board_and_manifest(
            replace_four_rejected=True, shift_timing_on_unchanged=True,
        )
        rebuilt = visual_review.ensure_candidates(
            rev, post_board, post_manifest, generate=_solid_png, archived_prior=archived_prior,
        )

        # Report archived to stale-review-*.yaml, yet all 5 accepted selects survived!
        assert not (rev / visual_review.REPORT).exists()
        assert list((rev / 'reviews/visual').glob('stale-review-*.yaml'))
        pending_scenes = sorted(sc for a in rebuilt['assets'] if not a.get('selected') for sc in a['scenes'])
        assert pending_scenes == ['S25', 'S31', 'S35', 'S41']
        rebuilt_by_path = {a['path']: a for a in rebuilt['assets']}
        for asset_path, chosen in expected_selected.items():
            assert rebuilt_by_path[asset_path]['selected'] == chosen


def test_queue_ticket_replacements_carries_over_unprocessed_selects_for_other_assets(tmp_path: Path) -> None:
    """PYH-001 2026-12-12: `queue_ticket_replacements(..., force=True)` archives `visual-review.yaml`
    when invalidating the contact sheet; accepted `select` decisions on non-replaced assets must survive."""
    rev = tmp_path / 'rev'
    rev.mkdir()
    write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_profile': 'r5_v1'})
    board, manifest = _pyh001_fixture_board_and_manifest()
    initial = visual_review.ensure_candidates(rev, board, manifest, generate=_solid_png)
    rejected_scenes = {'S25', 'S31', 'S35', 'S41'}
    _submit_round_select_n_reject_4(rev, event_id='ev-ticket', rejected_scenes=rejected_scenes)

    expected_selected = {
        asset['path']: asset['candidates'][-1]['path']
        for asset in initial['assets']
        if not any(sc in rejected_scenes for sc in asset['scenes'])
    }
    replaced_path = 'assets/illustrations/scale-and-tape-measure.png'
    spec = FORMAT_SPECS[board.format_profile]
    official = rev / replaced_path
    _solid_png('replacement', out=official, width=spec.width, height=spec.height, seed=99991)
    rep_sha = sha256_file(official)

    visual_review.queue_ticket_replacements(rev, {replaced_path: rep_sha}, force=True)

    assert not (rev / visual_review.REPORT).exists()
    assert list((rev / 'reviews/visual').glob('stale-review-*.yaml'))
    updated = read_yaml(rev / visual_review.CANDIDATES)
    by_path = {a['path']: a for a in updated['assets']}
    assert by_path[replaced_path]['selected'] is None
    assert by_path[replaced_path]['ticket_replacement_sha256'] == rep_sha
    for asset_path, chosen in expected_selected.items():
        assert by_path[asset_path]['selected'] == chosen


def test_scene_content_change_still_invalidates_and_legacy_scene_signature_stays_compatible(tmp_path: Path) -> None:
    """Timing-only edits preserve selections via `scene_content_signature`; narration/text/recipe edits
    still invalidate; legacy indexes having only `scene_signature` keep selections without re-review."""
    rev = tmp_path / 'rev'
    rev.mkdir()
    board, manifest = _pyh001_fixture_board_and_manifest()
    visual_review.ensure_candidates(rev, board, manifest, generate=_solid_png)
    _submit_round_select_n_reject_4(rev, event_id='ev-all', rejected_scenes=set(), bind_budget=False)
    accepted = visual_review.ensure_candidates(rev, board, manifest, generate=_solid_png)
    assert all(a.get('selected') for a in accepted['assets'])
    s01_selected = next(a['selected'] for a in accepted['assets'] if a['path'] == 'assets/illustrations/rice-bowl-table.png')
    s06_selected = next(a['selected'] for a in accepted['assets'] if a['path'] == 'assets/illustrations/evidence-balance-scale.png')

    # 1. Legacy index compatibility: strip `scene_content_signature` to mimic an existing pre-fix project.
    legacy = read_yaml(rev / visual_review.CANDIDATES)
    for asset in legacy['assets']:
        asset.pop('scene_content_signature', None)
    write_yaml_atomic(rev / visual_review.CANDIDATES, legacy)

    # Replace ONLY S25 recipe while S01 & S06 are untouched -> legacy `scene_signature` match keeps them!
    s25_only_manifest = manifest.model_copy(update={
        'assets': tuple(
            a.model_copy(update={'prompt': 'New scale prompt with clear pointer', 'seed': 77725})
            if a.path == 'assets/illustrations/scale-and-tape-measure.png' else a
            for a in manifest.assets
        ),
    })
    upgraded = visual_review.ensure_candidates(rev, board, s25_only_manifest, generate=_solid_png)
    up_by_path = {a['path']: a for a in upgraded['assets']}
    assert up_by_path['assets/illustrations/rice-bowl-table.png']['selected'] == s01_selected
    assert up_by_path['assets/illustrations/evidence-balance-scale.png']['selected'] == s06_selected
    assert up_by_path['assets/illustrations/rice-bowl-table.png'].get('scene_content_signature')
    assert up_by_path['assets/illustrations/scale-and-tape-measure.png']['selected'] is None

    # 2. Content change on S06 (changing on_screen_text / narration) MUST invalidate S06 selection,
    #    while timing-only change on S01 MUST keep S01 selection!
    shifted_board, _ = _pyh001_fixture_board_and_manifest(shift_timing_on_unchanged=True)
    edited_s06_board = shifted_board.model_copy(update={
        'scenes': tuple(
            sc.model_copy(update={'narration': 'Lời đọc cảnh S06 đã đổi nội dung hoàn toàn mới.'})
            if sc.id == 'S06' else sc
            for sc in shifted_board.scenes
        ),
    })
    after_edit = visual_review.ensure_candidates(rev, edited_s06_board, s25_only_manifest, generate=_solid_png)
    after_by_path = {a['path']: a for a in after_edit['assets']}
    assert after_by_path['assets/illustrations/rice-bowl-table.png']['selected'] == s01_selected
    assert after_by_path['assets/illustrations/evidence-balance-scale.png']['selected'] is None


@pytest.mark.parametrize('defect', ['unreserved', 'blocking_safety', 'style_hands', 'uninspected'])
def test_carryover_refuses_invalid_or_unsafe_unprocessed_report(tmp_path: Path, defect: str) -> None:
    """Carryover MUST NOT accept selections from unreserved, safety-stopped, style-blocking, or uninspected reports."""
    rev = tmp_path / defect
    rev.mkdir()
    write_yaml_atomic(rev / 'workflow/standards.yaml', {'quality_profile': 'r5_v1'})
    pre_board, pre_manifest = _pyh001_fixture_board_and_manifest()
    visual_review.ensure_candidates(rev, pre_board, pre_manifest, generate=_solid_png)
    report_path = _submit_round_select_n_reject_4(
        rev,
        event_id=f'ev-{defect}',
        rejected_scenes={'S25', 'S31', 'S35', 'S41'},
        bind_budget=(defect != 'unreserved'),
    )
    if defect != 'unreserved':
        report = read_yaml(report_path)
        if defect == 'blocking_safety':
            report['blocking_safety'] = True
            report['blocking_reason'] = 'Nghi vấn an toàn y khoa trên contact sheet.'
        elif defect == 'style_hands':
            for row in report['scenes']:
                if row['decision'] == 'select':
                    row['style_issues'] = ['style_hands: bàn tay 6 ngón']
        elif defect == 'uninspected':
            report['inspected_images'] = [report['inspected_images'][0]]
        write_yaml_atomic(report_path, report)
        # Re-bind report_sha256 in budget so budget reservation passes and the specific defect is tested.
        ledger = read_yaml(rev / review_budget.LEDGER)
        ledger['stages']['visual'][-1]['report_sha256'] = sha256_file(report_path)
        write_yaml_atomic(rev / review_budget.LEDGER, ledger)

    post_board, post_manifest = _pyh001_fixture_board_and_manifest(replace_four_rejected=True)
    rebuilt = visual_review.ensure_candidates(rev, post_board, post_manifest, generate=_solid_png)
    assert all(a.get('selected') is None for a in rebuilt['assets'])
