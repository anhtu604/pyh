import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {LAYOUTS, LayoutContext, type FrameLayout} from '../../layout';
import type {R5Contract, Scene} from '../../types';
import {computeRepeatedIllustrationMap} from '../../scenes/R5ShotScene';
import {
  formatDisplayText,
  hasSpokenFormText,
  isDuplicateOrNearDuplicateLine,
} from './displayText';
import {
  computePresentationPageGeometry,
  evaluatePresentationBuildBeat,
  PRESENTATION_BUILD_BEAT_RISE_FRAMES,
  PRESENTATION_BUILD_BEAT_TOTAL_FRAMES,
  PRESENTATION_LINE_REVEAL_FRAMES,
  PRESENTATION_MAX_STATIC_GAP_FRAMES,
  PRESENTATION_MIN_BODY_FONT_16X9,
  PRESENTATION_MIN_BODY_FONT_9X16,
  PRESENTATION_MIN_SECONDARY_FONT_16X9,
  PRESENTATION_MIN_TITLE_FONT_16X9,
  PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9,
  PresentationPage,
  resolveEffectivePresentationFooter,
} from './PresentationPage';
import pyh001Long from '../../__fixtures__/3d45/pyh001-16x9.json';
import {KeyPointCard, computeKeyPointCardGeometry} from './KeyPointCard';
import {ScaleChain} from './ScaleChain';
import {ZoomChain} from './ZoomChain';
import {TakeawayCard} from './TakeawayCard';
import {
  computePresentationPageBuildBeats,
  computePresentationVisibleEventFrames,
  countLegacyShotTransitionsPerMinute,
  countPageTransitionsPerMinute,
  MIN_PRESENTATION_PAGE_FRAMES,
  planPresentationTimeline,
} from './presentationPages';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 0,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080}),
}));

const renderWithLayout = (el: React.ReactElement, layout: FrameLayout): string =>
  renderToStaticMarkup(
    <LayoutContext.Provider value={layout}>{el}</LayoutContext.Provider>,
  );

const SAMPLE_CONTRACT: R5Contract = {
  questions: [
    {id: 'Q1', text: 'Nhịn ăn hay gạo lứt có bỏ đói riêng khối u?', hook_line_id: 'N01', answer_line_ids: ['N06', 'N20']},
    {id: 'Q2', text: 'Vì sao người bệnh mất cơ?', hook_line_id: 'N02', answer_line_ids: ['N15']},
  ],
  blocks: [
    {id: 'B1', line_ids: ['N01', 'N06', 'N07', 'N08'], question_ids: ['Q1'], takeaway_line_id: 'N08', professional_update: false},
    {id: 'B4', line_ids: ['N20', 'N21', 'N22', 'N23', 'N24', 'N27'], question_ids: ['Q1'], takeaway_line_id: 'N24', professional_update: true},
  ],
};

const makeScene = (overrides: Partial<Scene> & {id: string; start_frame: number; duration_frames: number}): Scene => ({
  schema_version: '1.0',
  narration: 'Nội dung kiểm tra.',
  visual: 'whiteboard',
  visual_assets: [{path: 'assets/brand/mascot/explain.png', role: 'mascot', pose: 'explain'}],
  ...overrides,
});

describe('displayText normalization & anti-repetition', () => {
  it('converts spoken Vietnamese dates, counts, units, and phonetics into display form without breaking idioms', () => {
    expect(
      formatDisplayText('Phần cập nhật này chốt ở ngày tìm hai mươi lăm tháng mười một năm hai nghìn không trăm hai mươi sáu.'),
    ).toBe('Phần cập nhật này chốt ở ngày tìm 25/11/2026.');

    expect(
      formatDisplayText('Tổng quan mới nhất công bố tháng chín năm hai nghìn không trăm hai mươi lăm.'),
    ).toBe('Tổng quan mới nhất công bố tháng 09/2025.');

    expect(
      formatDisplayText('Tổng cộng có sáu trăm hai mươi lăm người trong chín nghiên cứu, theo dõi từ hai tuần đến sáu chu kỳ.'),
    ).toBe('Tổng cộng có 625 người trong 9 nghiên cứu, theo dõi từ 2 tuần đến 6 chu kỳ.');

    expect(
      formatDisplayText('Hướng dẫn ét-pen năm hai nghìn không trăm hai mươi mốt đề nghị trên một gam cho mỗi ki lô gam, tới một phẩy năm gam prô-tê-in.'),
    ).toBe('Hướng dẫn ESPEN năm 2021 đề nghị trên 1 g/kg, tới 1,5 g protein.');

    expect(formatDisplayText('Không giảm độc tính trên độ hai.')).toBe('Không giảm độc tính trên độ 2.');

    // Keeps non-numeric idiomatic phrasing untouched
    expect(formatDisplayText('Khối u không ngồi đói một mình.')).toBe('Khối u không ngồi đói một mình.');
    expect(hasSpokenFormText('tháng chín năm hai nghìn không trăm hai mươi lăm')).toBe(true);
    expect(hasSpokenFormText('tháng 09/2025 · 625 người · 1,5 g/kg')).toBe(false);
  });

  it('rejects exact and near-duplicate lines cleanly', () => {
    const existing = ['Cập nhật 25/11/2026: tổng quan mới nhất tháng 09/2025'];
    expect(isDuplicateOrNearDuplicateLine('Cập nhật 25/11/2026: tổng quan mới nhất tháng 09/2025', existing)).toBe(true);
    expect(isDuplicateOrNearDuplicateLine('Tổng quan mới nhất tháng 09/2025', existing)).toBe(true);
    expect(isDuplicateOrNearDuplicateLine('7 RCT, 2 không ngẫu nhiên; theo dõi 2 tuần–6 chu kỳ', existing)).toBe(false);
  });
});

describe('planPresentationTimeline & PresentationPage', () => {
  it('groups consecutive shots in the same idea block into steady >=8s Pages while keeping special scenes intact', () => {
    const scenes: Scene[] = [
      // S20 + S21 share B4 -> should merge into one steady 20s list page with display dates
      makeScene({
        id: 'S20',
        script_line_id: 'N20',
        start_frame: 0,
        duration_frames: 228,
        on_screen_text: 'Tách lịch nhịn ăn nghiên cứu với tự kiêng ở nhà',
        narration: 'Nhịn ăn đang được nghiên cứu cùng điều trị.',
        visual_assets: [
          {path: 'assets/illustrations/medical-literature-stack.png', role: 'whiteboard'},
          {path: 'assets/brand/mascot/explain.png', role: 'mascot', pose: 'explain'},
        ],
        resolved_shots: [
          {
            id: 'S20_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: ['assets/illustrations/medical-literature-stack.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 140,
            actions: [],
            text_windows: [{kind: 'label', text: 'Nghiên cứu', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 140}],
          },
          {
            id: 'S20_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: ['assets/illustrations/medical-literature-stack.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 140,
            end_frame: 228,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Chưa thể làm căn cứ tự kiêng', claim_ids: ['C01'], exception_reason: null, start_frame: 140, end_frame: 228}],
          },
        ],
      }),
      makeScene({
        id: 'S21',
        script_line_id: 'N21',
        start_frame: 228,
        duration_frames: 375,
        on_screen_text: 'Cập nhật 25/11/2026: tổng quan mới nhất tháng 09/2025',
        narration: 'Phần cập nhật chốt ở ngày tìm hai mươi lăm tháng mười một năm hai nghìn không trăm hai mươi sáu. Tổng quan mới nhất công bố tháng chín năm hai nghìn không trăm hai mươi lăm.',
        words: [
          {text: 'Phần', start_frame: 0, end_frame: 15},
          {text: 'Tổng', start_frame: 150, end_frame: 170},
        ],
        resolved_shots: [
          {
            id: 'S21_SH01',
            kind: 'mechanism',
            tier: null,
            component: 'ReferenceDistribution',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 109,
            actions: [],
            text_windows: [{kind: 'label', text: '25/11/2026', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 109}],
          },
          {
            id: 'S21_SH02',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 109,
            end_frame: 375,
            actions: [],
            text_windows: [{kind: 'label', text: 'Tháng 09/2025', claim_ids: [], exception_reason: null, start_frame: 109, end_frame: 375}],
          },
        ],
      }),
      // S27 is a special Forest Plot (must stay intact!)
      makeScene({
        id: 'S27',
        script_line_id: 'N27',
        start_frame: 603,
        duration_frames: 240,
        on_screen_text: 'RR 1,038 (KTC 95%: 0,844–1,278)',
        narration: 'Tỉ số nguy cơ RR 1,038.',
        resolved_shots: [
          {
            id: 'S27_SH01',
            kind: 'mechanism',
            tier: null,
            component: 'ReferenceDistribution',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 240,
            actions: [],
            text_windows: [{kind: 'label', text: 'RR 1,038 (KTC 95%: 0,844–1,278)', claim_ids: ['C02'], exception_reason: null, start_frame: 0, end_frame: 240}],
          },
        ],
      }),
    ];

    const repeated = computeRepeatedIllustrationMap(scenes);
    const timeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, repeated, 'youtube_long');
    expect(timeline).toHaveLength(2);
    expect(timeline[0].kind).toBe('page');
    expect(timeline[1].kind).toBe('scene_slice');

    if (timeline[0].kind === 'page') {
      const p = timeline[0].page;
      expect(p.endFrame - p.startFrame).toBe(603);
      expect(p.endFrame - p.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
      expect(p.kicker).toBe('CẬP NHẬT BẰNG CHỨNG');
      expect(p.lines.length).toBeGreaterThanOrEqual(2);
      expect(p.lines.some((l) => l.text.includes('25/11/2026'))).toBe(true);
      for (const line of p.lines) {
        expect(hasSpokenFormText(line.text)).toBe(false);
      }
      expect(hasSpokenFormText(p.title)).toBe(false);
    }

    const beforeRate = countLegacyShotTransitionsPerMinute(scenes, 843);
    const afterRate = countPageTransitionsPerMinute(timeline, 843);
    expect(afterRate).toBeLessThan(beforeRate);
  });

  it('merges trailing short TakeawayCard (~2s) as a single page footer and reveals lines progressively at speech timing with fixed coordinates', () => {
    const scenes: Scene[] = [
      makeScene({
        id: 'S07',
        script_line_id: 'N07',
        start_frame: 0,
        duration_frames: 318,
        on_screen_text: 'Tránh hạn chế năng lượng khi suy dinh dưỡng',
        narration: 'Đang suy dinh dưỡng, cần tránh chế độ hạn chế năng lượng. Cần đánh giá dinh dưỡng trước khi chỉnh khẩu phần.',
        words: [
          {text: 'Đang', start_frame: 0, end_frame: 20},
          {text: 'Cần', start_frame: 160, end_frame: 175},
          {text: 'đánh', start_frame: 175, end_frame: 195},
        ],
        visual_assets: [
          {path: 'assets/illustrations/pr4-02-s07-meal-assessment-desk.png', role: 'whiteboard'},
        ],
        resolved_shots: [
          {
            id: 'S07_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: ['assets/illustrations/pr4-02-s07-meal-assessment-desk.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 100,
            actions: [],
            text_windows: [{kind: 'label', text: 'Suy dinh dưỡng', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 100}],
          },
          {
            id: 'S07_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: ['assets/illustrations/pr4-02-s07-meal-assessment-desk.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 100,
            end_frame: 318,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Tránh chế độ hạn chế năng lượng', claim_ids: ['C01'], exception_reason: null, start_frame: 100, end_frame: 220}],
          },
        ],
      }),
      makeScene({
        id: 'S08',
        script_line_id: 'N08',
        start_frame: 318,
        duration_frames: 68, // 2.3s trailing takeaway
        on_screen_text: 'Ăn kiêng chưa phải cách chữa ung thư.',
        narration: 'Ăn kiêng chưa phải cách chữa ung thư.',
        resolved_shots: [
          {
            id: 'S08_SH01',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 68,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Ăn kiêng chưa phải cách chữa ung thư.', claim_ids: ['C01'], exception_reason: null, start_frame: 0, end_frame: 68}],
          },
        ],
      }),
    ];

    const timeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, null, 'youtube_long');
    expect(timeline).toHaveLength(1);
    expect(timeline[0].kind).toBe('page');
    if (timeline[0].kind !== 'page') return;

    const page = timeline[0].page;
    expect(page.layoutKind).toBe('split');
    expect(page.illustrationPath).toBe('assets/illustrations/pr4-02-s07-meal-assessment-desk.png');
    expect(page.endFrame - page.startFrame).toBe(386);
    expect(page.takeawayFooter?.text).toBe('Ăn kiêng chưa phải cách chữa ung thư.');
    expect(page.takeawayFooter?.revealFrame).toBe(318);

    // Render at start, mid, end frames of the SAME page and verify progressive reveal & fixed geometry
    const startHtml = renderWithLayout(<PresentationPage page={page} frame={page.startFrame} />, LAYOUTS.youtube_long);
    const midFrame = page.lines[page.lines.length - 1].revealFrame + 10;
    const midHtml = renderWithLayout(<PresentationPage page={page} frame={midFrame} />, LAYOUTS.youtube_long);
    const endHtml = renderWithLayout(<PresentationPage page={page} frame={page.takeawayFooter!.revealFrame + 5} />, LAYOUTS.youtube_long);

    expect(startHtml).toContain('data-revealed-count="1"');
    expect(startHtml).toContain('data-has-footer="false"');
    expect(midHtml).toContain(`data-revealed-count="${page.lines.length}"`);
    expect(endHtml).toContain('data-has-footer="true"');
    expect(endHtml).toContain('Ăn kiêng chưa phải cách chữa ung thư.');

    // Fixed geometry contract & r2 fill/scale thresholds
    const gStart = computePresentationPageGeometry(LAYOUTS.youtube_long, page);
    const gOtherList = computePresentationPageGeometry(LAYOUTS.youtube_long, {
      layoutKind: 'list',
      title: page.title,
      lines: page.lines.slice(0, 1),
      mascotPath: null,
      takeawayFooter: null,
      sceneSlices: page.sceneSlices,
    });
    expect(gStart.kickerBox.top).toBe(gOtherList.kickerBox.top);
    expect(gStart.titleBox.top).toBe(gOtherList.titleBox.top);
    expect(gStart.listBox.top).toBe(gOtherList.listBox.top);
    expect(gStart.titleFontSize).toBeGreaterThanOrEqual(PRESENTATION_MIN_TITLE_FONT_16X9);
    expect(gStart.bodyFontSize).toBeGreaterThanOrEqual(PRESENTATION_MIN_BODY_FONT_16X9);
    expect(gStart.kickerFontSize).toBeGreaterThanOrEqual(PRESENTATION_MIN_SECONDARY_FONT_16X9);
    expect(gOtherList.bodyFontSize).toBeGreaterThan(PRESENTATION_MIN_BODY_FONT_16X9);
    expect(gStart.mascotBox).toBeNull();
    expect(gOtherList.mascotBox).toBeNull();

    // Split image occupies ~45% frame width & spans nearly the full body zone (~>=75% total safe height)
    expect(gStart.splitImageBox).not.toBeNull();
    expect(gStart.splitImageBox!.width / 1920).toBeGreaterThanOrEqual(0.42);
    expect(gStart.splitImageBox!.width / 1920).toBeLessThanOrEqual(0.48);
    expect(gStart.splitImageBox!.height).toBe(gStart.listBox.height);
    const totalOccupiedBottom = gStart.footerBox
      ? gStart.footerBox.top + gStart.footerBox.height
      : gStart.listBox.top + gStart.listBox.height;
    expect((totalOccupiedBottom - gStart.kickerBox.top) / 1080).toBeGreaterThanOrEqual(0.8);

    // 9:16 portrait layout: >=52px body, large split image, and suppresses redundant "Chốt" duplicating live subtitle
    const portraitTimeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, null, 'vertical_clip');
    expect(portraitTimeline[0].kind).toBe('page');
    if (portraitTimeline[0].kind === 'page') {
      const pPage = portraitTimeline[0].page;
      expect(resolveEffectivePresentationFooter(pPage, true)).toBeNull();
      const pGeom = computePresentationPageGeometry(LAYOUTS.vertical_clip, pPage);
      expect(pGeom.bodyFontSize).toBeGreaterThanOrEqual(PRESENTATION_MIN_BODY_FONT_9X16);
      expect(pGeom.splitImageBox!.width).toBeGreaterThanOrEqual(900);
      expect(pGeom.footerBox).toBeNull();
      const pEndHtml = renderWithLayout(
        <PresentationPage page={pPage} frame={pPage.endFrame - 5} />,
        LAYOUTS.vertical_clip,
      );
      expect(pEndHtml).toContain('data-layout="9:16"');
      expect(pEndHtml).toContain('data-has-footer="false"');
    expect(pEndHtml).toContain('aria-label="Phụ đề đang đọc"');
      expect(pEndHtml).not.toContain('data-page-footer="true"');
    }
  });

  it('3D.43: forbids active-line highlight, karaoke sweep, and narration-progress bars; revealed lines share identical static style after <=0.4s fade-in', () => {
    expect(PRESENTATION_LINE_REVEAL_FRAMES / 30).toBeLessThanOrEqual(0.4);
    expect(PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9).toBeCloseTo(0.45, 2);

    const scenes: Scene[] = [
      makeScene({
        id: 'S20',
        script_line_id: 'N20',
        start_frame: 0,
        duration_frames: 240,
        on_screen_text: 'Tách lịch nhịn ăn nghiên cứu với tự kiêng ở nhà',
        narration: 'Nhịn ăn đang được nghiên cứu ngắn hạn cùng điều trị.',
        resolved_shots: [
          {
            id: 'S20_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: ['assets/illustrations/medical-literature-stack.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 140,
            actions: [],
            text_windows: [
              {kind: 'label', text: 'Nghiên cứu', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 140},
            ],
          },
          {
            id: 'S20_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: ['assets/illustrations/medical-literature-stack.png'],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 140,
            end_frame: 240,
            actions: [],
            text_windows: [
              {kind: 'takeaway', text: 'Chưa thể làm căn cứ tự kiêng', claim_ids: ['C01'], exception_reason: null, start_frame: 140, end_frame: 240},
            ],
          },
        ],
      }),
      makeScene({
        id: 'S21',
        script_line_id: 'N21',
        start_frame: 240,
        duration_frames: 360,
        on_screen_text: 'Cập nhật 25/11/2026: tổng quan mới nhất tháng 09/2025',
        narration: 'Phần cập nhật chốt ở ngày 25/11/2026. Tổng quan mới nhất công bố tháng 09/2025.',
        resolved_shots: [
          {
            id: 'S21_SH01',
            kind: 'mechanism',
            tier: null,
            component: 'ReferenceDistribution',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 180,
            actions: [],
            text_windows: [
              {kind: 'label', text: '25/11/2026', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180},
            ],
          },
          {
            id: 'S21_SH02',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 180,
            end_frame: 360,
            actions: [],
            text_windows: [
              {kind: 'label', text: 'Tháng 09/2025', claim_ids: [], exception_reason: null, start_frame: 180, end_frame: 360},
            ],
          },
        ],
      }),
    ];

    const timeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, null, 'youtube_long');
    expect(timeline).toHaveLength(1);
    expect(timeline[0].kind).toBe('page');
    if (timeline[0].kind !== 'page') return;
    const page = timeline[0].page;

    expect(page.layoutKind).toBe('list');
    expect(page.endFrame - page.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
    expect(page.lines.length).toBeGreaterThanOrEqual(2);

    // After all lines finish fading in (<=0.4s), frames across steady narration must be byte-for-byte identical:
    // proves zero color change, zero width/progress bar growth, and zero drifting gradient/text.
    const lastReveal = page.lines[page.lines.length - 1].revealFrame;
    const steadyFrameA = lastReveal + PRESENTATION_LINE_REVEAL_FRAMES + 2;
    const steadyFrameB = Math.min(page.endFrame - 10, steadyFrameA + 45);
    expect(steadyFrameB).toBeGreaterThan(steadyFrameA);

    const htmlA = renderWithLayout(<PresentationPage page={page} frame={steadyFrameA} />, LAYOUTS.youtube_long);
    const htmlB = renderWithLayout(<PresentationPage page={page} frame={steadyFrameB} />, LAYOUTS.youtube_long);

    expect(htmlA).toBe(htmlB);
    expect(htmlA).not.toContain('data-active-line-index');
    expect(htmlA).not.toContain('data-line-state="active"');
    expect(htmlA).not.toContain('linear-gradient');
    expect(htmlA).not.toContain('#EAF7F6');
    expect(htmlA).not.toContain('data-page-ambient');
    expect(htmlA).toContain('data-vertical-align="center"');
    expect(htmlA).toContain('justify-content:center');

    // Static divider has NO inner width-growing progress child.
    expect(htmlA).toMatch(/data-page-divider="true"[^>]*><\/div>/);

    // Every revealed line card has IDENTICAL inline style (same background, border, shadow, opacity:1, no transform).
    const lineStyleMatches = [
      ...htmlA.matchAll(/data-page-line-index="\d+"[^>]*style="([^"]+)"/g),
    ].map((m) => m[1]);
    expect(lineStyleMatches.length).toBe(page.lines.length);
    for (const styleAttr of lineStyleMatches) {
      expect(styleAttr).toBe(lineStyleMatches[0]);
      expect(styleAttr).toContain('opacity:1');
      expect(styleAttr).not.toContain('transform');
    }

    // Neutral SVG icons and concise doctor-approved keywords appear quietly with lines.
    expect(htmlA).toContain('data-line-icon="');
    expect(htmlA).toContain('<svg ');
    expect(htmlA).toContain('data-page-keywords="true"');
    expect(htmlA).toContain('data-page-keyword="25/11/2026"');
  });

  it('3D.43: transitions page only on idea-block change while holding each page >= ~8s', () => {
    const scenes: Scene[] = [
      makeScene({
        id: 'S07',
        script_line_id: 'N07',
        start_frame: 0,
        duration_frames: 260,
        on_screen_text: 'Tránh hạn chế năng lượng khi suy dinh dưỡng',
        narration: 'Đang suy dinh dưỡng, cần tránh chế độ hạn chế năng lượng.',
        resolved_shots: [
          {
            id: 'S07_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 130,
            actions: [],
            text_windows: [{kind: 'label', text: 'Suy dinh dưỡng', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 130}],
          },
          {
            id: 'S07_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 130,
            end_frame: 260,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Tránh chế độ hạn chế năng lượng', claim_ids: ['C01'], exception_reason: null, start_frame: 130, end_frame: 260}],
          },
        ],
      }),
      makeScene({
        id: 'S08',
        script_line_id: 'N08',
        start_frame: 260,
        duration_frames: 70,
        on_screen_text: 'Ăn kiêng chưa phải cách chữa ung thư.',
        narration: 'Ăn kiêng chưa phải cách chữa ung thư.',
        resolved_shots: [
          {
            id: 'S08_SH01',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 70,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Ăn kiêng chưa phải cách chữa ung thư.', claim_ids: ['C01'], exception_reason: null, start_frame: 0, end_frame: 70}],
          },
        ],
      }),
      // Block changes from B1 -> B4 (new major idea) -> must start a new Page!
      makeScene({
        id: 'S20',
        script_line_id: 'N20',
        start_frame: 330,
        duration_frames: 260,
        on_screen_text: 'Tách lịch nhịn ăn nghiên cứu với tự kiêng ở nhà',
        narration: 'Nhịn ăn đang được nghiên cứu cùng điều trị nhưng chưa thể tự kiêng ở nhà.',
        resolved_shots: [
          {
            id: 'S20_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 130,
            actions: [],
            text_windows: [{kind: 'label', text: 'Nghiên cứu', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 130}],
          },
          {
            id: 'S20_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 130,
            end_frame: 260,
            actions: [],
            text_windows: [{kind: 'takeaway', text: 'Chưa thể làm căn cứ tự kiêng', claim_ids: ['C01'], exception_reason: null, start_frame: 130, end_frame: 260}],
          },
        ],
      }),
    ];

    const timeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, null, 'youtube_long');
    expect(timeline).toHaveLength(2);
    expect(timeline[0].kind).toBe('page');
    expect(timeline[1].kind).toBe('page');
    if (timeline[0].kind !== 'page' || timeline[1].kind !== 'page') return;

    expect(timeline[0].page.blockId).toBe('B1');
    expect(timeline[0].page.endFrame - timeline[0].page.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
    expect(timeline[1].page.blockId).toBe('B4');
    expect(timeline[1].page.endFrame - timeline[1].page.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
    expect(timeline[1].page.startFrame).toBe(timeline[0].page.endFrame);
  });

  it('3D.43: removes progress bars, active-line highlights, and pulsing labels across KeyPointCard, TakeawayCard, ScaleChain, and ZoomChain', () => {
    const shot = {
      id: 'SH_AUDIT',
      kind: 'recap' as const,
      tier: 'organ',
      component: 'TakeawayCard' as const,
      asset_paths: ['assets/medanim/sample-organ.svg'],
      question_ids: ['Q1'],
      long_shot_reason: null,
      start_frame: 0,
      end_frame: 240,
      actions: [
        {actor: 'a', compartment: 'b', change: 'c1', outcome: 'o1', start_frame: 0, end_frame: 120},
        {actor: 'a', compartment: 'b', change: 'c2', outcome: 'o2', start_frame: 120, end_frame: 240},
      ],
      text_windows: [
        {kind: 'label' as const, text: 'Nhãn một', claim_ids: ['C01'], exception_reason: null, start_frame: 0, end_frame: 240},
        {kind: 'label' as const, text: 'Nhãn hai', claim_ids: ['C02'], exception_reason: null, start_frame: 60, end_frame: 240},
      ],
    };

    const kpItems = [
      {id: 'kp-1', indexLabel: '01', text: 'Dòng thông tin thứ nhất rõ ràng', accentColor: '#18A6A6', startFrame: 0, endFrame: 120, claimIds: ['C01']},
      {id: 'kp-2', indexLabel: '02', text: 'Dòng thông tin thứ hai rõ ràng', accentColor: '#F4B942', startFrame: 60, endFrame: 240, claimIds: ['C02']},
    ];
    const kpGeom = computeKeyPointCardGeometry({shot, layout: LAYOUTS.youtube_long, items: kpItems, frame: 100});
    expect(kpGeom.motion).toEqual({tx: 0, ty: 0, scale: 1});
    // Vertically centered in 16:9 frame
    const kpTop = kpGeom.kickerBox.top;
    const kpBottom = kpGeom.stackBox.top + kpGeom.stackBox.height;
    expect(Math.abs(kpTop - (1080 - kpBottom))).toBeLessThanOrEqual(4);

    const kpHtmlA = renderWithLayout(<KeyPointCard shot={shot} layout={LAYOUTS.youtube_long} kicker="ĐIỂM CHÍNH" items={kpItems} frame={100} />, LAYOUTS.youtube_long);
    const kpHtmlB = renderWithLayout(<KeyPointCard shot={shot} layout={LAYOUTS.youtube_long} kicker="ĐIỂM CHÍNH" items={kpItems} frame={180} />, LAYOUTS.youtube_long);
    expect(kpHtmlA).toBe(kpHtmlB);
    expect(kpHtmlA).not.toContain('data-keypoint-active=');
    expect(kpHtmlA).not.toContain('bottom:0;height:6px');

    const tcHtmlA = renderWithLayout(<TakeawayCard shot={shot} layout={LAYOUTS.youtube_long} assets={[]} text="Chốt ngắn gọn dễ hiểu" claimIds={['C01']} frame={30} />, LAYOUTS.youtube_long);
    const tcHtmlB = renderWithLayout(<TakeawayCard shot={shot} layout={LAYOUTS.youtube_long} assets={[]} text="Chốt ngắn gọn dễ hiểu" claimIds={['C01']} frame={180} />, LAYOUTS.youtube_long);
    expect(tcHtmlA).toBe(tcHtmlB);

    const scHtml = renderWithLayout(
      <ScaleChain
        shot={{...shot, component: 'ScaleChain'}}
        layout={LAYOUTS.youtube_long}
        tiers={[{id: 'organ', label: 'Gan'}]}
        anatomy={{subject: 'muscle_protein_turnover', state: 'normal', severity: 0, motion: 'x'}}
        frame={150}
      />,
      LAYOUTS.youtube_long,
    );
    expect(scHtml).not.toContain('data-scalechain-cue-steps');
    expect(scHtml).not.toContain('data-label-newest');

    const zcHtml = renderWithLayout(
      <ZoomChain
        shot={{...shot, component: 'ZoomChain'}}
        layout={LAYOUTS.youtube_long}
        assets={[{path: 'assets/medanim/sample-organ.svg', author: 'A', license: 'CC0'}]}
        fromAnchor={{tierId: 'organ', x: 0.35, y: 0.45}}
        toAnchor={{tierId: 'organ', x: 0.6, y: 0.55}}
        landmarks={[
          {id: 'l1', label: 'Mốc một', x: 0.3, y: 0.4, claimIds: ['C01']},
          {id: 'l2', label: 'Mốc hai', x: 0.6, y: 0.5, claimIds: ['C02']},
        ]}
        frame={150}
      />,
      LAYOUTS.youtube_long,
    );
    expect(zcHtml).not.toContain('data-landmark-active=');
    expect(zcHtml).not.toContain('opacity:0.68');
  });

  it('3D.54: keeps visible event gaps <= 5s across a 26s held page with structural build-up cues, zero word highlight, and fixed layout', () => {
    const scenes: Scene[] = [
      makeScene({
        id: 'S60',
        script_line_id: 'N20',
        start_frame: 0,
        duration_frames: 480, // 16s
        on_screen_text: 'Nhịn ăn dài ngày không bỏ đói riêng khối u mà làm cạn dự trữ cơ thể',
        narration:
          'Nhịn ăn dài ngày không bỏ đói riêng khối u. Cơ thể sẽ phải huy động dự trữ từ cơ và gan trước.',
        visual_assets: [],
        resolved_shots: [
          {
            id: 'S60_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 480,
            actions: [],
            text_windows: [
              {kind: 'label', text: 'Dự trữ cơ', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 480},
            ],
          },
        ],
      }),
      makeScene({
        id: 'S61',
        script_line_id: 'N21',
        start_frame: 480,
        duration_frames: 300, // 10s -> total 780 frames = 26.0s
        on_screen_text: 'Đánh giá dinh dưỡng sớm trước khi chỉnh khẩu phần',
        narration: 'Cần đánh giá dinh dưỡng sớm trước khi thay đổi khẩu phần trong quá trình điều trị.',
        visual_assets: [],
        resolved_shots: [
          {
            id: 'S61_SH01',
            kind: 'story',
            tier: null,
            component: 'StoryShot',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 0,
            end_frame: 180,
            actions: [],
            text_windows: [],
          },
          {
            id: 'S61_SH02',
            kind: 'recap',
            tier: null,
            component: 'TakeawayCard',
            asset_paths: [],
            question_ids: ['Q1'],
            long_shot_reason: null,
            start_frame: 180,
            end_frame: 300,
            actions: [],
            text_windows: [
              {kind: 'takeaway', text: 'Đánh giá dinh dưỡng sớm với đội điều trị', claim_ids: ['C01'], exception_reason: null, start_frame: 180, end_frame: 300},
            ],
          },
        ],
      }),
    ];

    const timeline = planPresentationTimeline(scenes, SAMPLE_CONTRACT, null, 'youtube_long');
    expect(timeline).toHaveLength(1);
    expect(timeline[0].kind).toBe('page');
    if (timeline[0].kind !== 'page') return;

    const page = timeline[0].page;
    expect(page.layoutKind).toBe('list');
    expect(page.endFrame - page.startFrame).toBe(780); // full 26s page, NOT cut short

    const beats = page.buildBeats ?? computePresentationPageBuildBeats(page, false);
    expect(beats.length).toBeGreaterThanOrEqual(4);
    // Beats never overlap and always settle before page end
    for (let i = 0; i < beats.length; i += 1) {
      expect(beats[i].endFrame).toBeLessThanOrEqual(page.endFrame);
      if (i > 0) {
        expect(beats[i].startFrame).toBeGreaterThanOrEqual(beats[i - 1].endFrame);
      }
    }

    // No consecutive gap between visible events exceeds 5.0s (150 frames); bounded by 4.5s (135 frames)
    const events = computePresentationVisibleEventFrames(page, false);
    expect(events[0]).toBe(page.startFrame);
    expect(events[events.length - 1]).toBe(page.endFrame);
    let maxGap = 0;
    for (let i = 0; i < events.length - 1; i += 1) {
      maxGap = Math.max(maxGap, events[i + 1] - events[i]);
    }
    expect(maxGap).toBeLessThanOrEqual(PRESENTATION_MAX_STATIC_GAP_FRAMES);
    expect(maxGap).toBeLessThanOrEqual(150); // <= 5.0s at 30fps

    // Check resting vs peak build-up beat rendering: structural cues animate while text & layout stay fixed
    const firstBeat = beats[0];
    const peakFrame = firstBeat.startFrame + PRESENTATION_BUILD_BEAT_RISE_FRAMES + 4;
    const afterSettleFrame = firstBeat.startFrame + PRESENTATION_BUILD_BEAT_TOTAL_FRAMES + 2;
    expect(evaluatePresentationBuildBeat(peakFrame, firstBeat, page.endFrame).intensity).toBe(1);
    expect(evaluatePresentationBuildBeat(afterSettleFrame, firstBeat, page.endFrame).active).toBe(false);

    const restHtml = renderWithLayout(<PresentationPage page={page} frame={page.startFrame + 30} />, LAYOUTS.youtube_long);
    const beatHtml = renderWithLayout(<PresentationPage page={page} frame={peakFrame} />, LAYOUTS.youtube_long);
    const settledHtml = renderWithLayout(<PresentationPage page={page} frame={afterSettleFrame} />, LAYOUTS.youtube_long);

    expect(restHtml).toContain('data-build-beat="none"');
    expect(beatHtml).toContain(`data-build-beat="${firstBeat.id}"`);
    expect(beatHtml).toContain('data-line-build-frame="true"');
    expect(beatHtml).toContain('data-line-build-underline="true"');
    expect(beatHtml).toContain('data-line-build-halo="true"');
    expect(settledHtml).toContain('data-build-beat="none"');
    expect(settledHtml).not.toContain('data-line-build-frame="true"');

    // Zero word-level karaoke highlight, zero active-line background tint, static divider preserved
    for (const html of [restHtml, beatHtml, settledHtml]) {
      expect(html).not.toContain('data-active-line-index');
      expect(html).not.toContain('data-line-state="active"');
      expect(html).not.toContain('linear-gradient');
      expect(html).not.toContain('#EAF7F6');
      expect(html).toMatch(/data-page-divider="true"[^>]*><\/div>/);
    }

    // Card outer style & text style remain identical between resting and peak beat (zero layout shift, zero text highlight)
    const extractBoxStyles = (html: string) => ({
      kicker: html.match(/data-page-kicker="true"[^>]*style="([^"]+)"/)?.[1],
      title: html.match(/data-page-title="true"[^>]*style="([^"]+)"/)?.[1],
      divider: html.match(/data-page-divider="true"[^>]*style="([^"]+)"/)?.[1],
      list: html.match(/data-page-list="true"[^>]*style="([^"]+)"/)?.[1],
      line0: html.match(/data-page-line-index="0"[^>]*style="([^"]+)"/)?.[1],
    });
    expect(extractBoxStyles(beatHtml)).toEqual(extractBoxStyles(restHtml));
    expect(extractBoxStyles(settledHtml)).toEqual(extractBoxStyles(restHtml));
    // Text keeps static navy #12304A and fontWeight 700 across beat peak
    expect(beatHtml).toContain('font-weight:700;line-height:1.18;color:#12304A;flex:1');
  });

  it('3D.54: applies gentle <=12% split illustration drift without shifting panel box and keeps every PYH-001 16:9 page gap <= 5s', () => {
    const scenes = pyh001Long.scenes as unknown as Scene[];
    const contract = pyh001Long.r5_contract as unknown as R5Contract;
    const repeated = computeRepeatedIllustrationMap(scenes);
    const timeline = planPresentationTimeline(scenes, contract, repeated, 'youtube_long');
    const pages = timeline.filter((seg) => seg.kind === 'page').map((seg) => seg.page);
    expect(pages.length).toBeGreaterThan(5);

    let checkedSplit = false;
    for (const page of pages) {
      const events = computePresentationVisibleEventFrames(page, false);
      for (let i = 0; i < events.length - 1; i += 1) {
        expect(events[i + 1] - events[i]).toBeLessThanOrEqual(150); // <= 5.0s
      }
      if (!checkedSplit && page.layoutKind === 'split' && page.endFrame - page.startFrame >= 240) {
        checkedSplit = true;
        const fA = page.startFrame + 30;
        const fB = page.startFrame + 120;
        const htmlA = renderWithLayout(<PresentationPage page={page} frame={fA} />, LAYOUTS.youtube_long);
        const htmlB = renderWithLayout(<PresentationPage page={page} frame={fB} />, LAYOUTS.youtube_long);
        expect(htmlA).toContain('data-presentation-drift="true"');
        expect(htmlB).toContain('data-presentation-drift="true"');
        const boxA = htmlA.match(/data-page-illustration="true"[^>]*style="([^"]+)"/)?.[1];
        const boxB = htmlB.match(/data-page-illustration="true"[^>]*style="([^"]+)"/)?.[1];
        expect(boxA).toBe(boxB); // fixed panel coordinates
        const transformA = htmlA.match(/transform:(translate\([^)]+\) scale\(([\d.]+)\))/)?.[1];
        const transformB = htmlB.match(/transform:(translate\([^)]+\) scale\(([\d.]+)\))/)?.[1];
        expect(transformA).toBeTruthy();
        expect(transformB).toBeTruthy();
        expect(transformA).not.toBe(transformB);
        const scaleB = Number(htmlB.match(/scale\(([\d.]+)\)/)?.[1] ?? '0');
        expect(scaleB).toBeGreaterThanOrEqual(1.04);
        expect(scaleB).toBeLessThanOrEqual(1.12);
      }
    }
    expect(checkedSplit).toBe(true);
  });
});
