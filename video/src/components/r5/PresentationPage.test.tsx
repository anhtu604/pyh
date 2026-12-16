import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  LAYOUTS,
  LayoutContext,
  SHORTS_LEFT_SAFE_MARGIN,
  SHORTS_RIGHT_SAFE_MARGIN,
  SHORTS_TOP_SAFE_MARGIN,
  shortsContentSafeBox,
  type FrameLayout,
} from '../../layout';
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
      const portraitSafe = shortsContentSafeBox(LAYOUTS.vertical_clip);
      expect(pGeom.bodyFontSize).toBeGreaterThanOrEqual(PRESENTATION_MIN_BODY_FONT_9X16);
      expect(pGeom.kickerBox.top).toBeGreaterThanOrEqual(SHORTS_TOP_SAFE_MARGIN);
      expect(pGeom.titleBox.top).toBeGreaterThanOrEqual(SHORTS_TOP_SAFE_MARGIN);
      expect(pGeom.kickerBox.left).toBeGreaterThanOrEqual(SHORTS_LEFT_SAFE_MARGIN);
      expect(LAYOUTS.vertical_clip.frame.width - (pGeom.kickerBox.left + pGeom.kickerBox.width)).toBeGreaterThanOrEqual(
        SHORTS_RIGHT_SAFE_MARGIN,
      );
      expect(pGeom.splitImageBox!.width).toBe(portraitSafe.width);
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

  it('FX2 1a: a 26s held page reveals each line when narrated, inserts no build-up beats, and stays pixel-still after the last reveal', () => {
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

    // FX2 (bác sĩ 2026-12-12, 1a): no forced build-up beats; a long hold is only a gate warning.
    const beats = page.buildBeats ?? computePresentationPageBuildBeats(page, false);
    expect(beats).toEqual([]);
    expect(computePresentationPageBuildBeats(page, false)).toEqual([]);

    // Visible events are only page start/end, narrated line reveals and the footer reveal.
    const events = computePresentationVisibleEventFrames(page, false);
    expect(events[0]).toBe(page.startFrame);
    expect(events[events.length - 1]).toBe(page.endFrame);
    const revealFrames = new Set<number>([
      page.startFrame,
      page.endFrame,
      ...page.lines.map((l) => l.revealFrame),
      ...(page.takeawayFooter ? [page.takeawayFooter.revealFrame] : []),
    ]);
    for (const ev of events) {
      expect(revealFrames.has(ev)).toBe(true);
    }
    // A held gap longer than the advisory threshold is allowed (warning only, never extra motion).
    let maxGap = 0;
    for (let i = 0; i < events.length - 1; i += 1) {
      maxGap = Math.max(maxGap, events[i + 1] - events[i]);
    }
    expect(maxGap).toBeGreaterThan(PRESENTATION_MAX_STATIC_GAP_FRAMES);

    // The explicit beat envelope still settles (kept for authored beats only).
    const authoredBeat = {startFrame: page.startFrame + 200};
    expect(evaluatePresentationBuildBeat(authoredBeat.startFrame + PRESENTATION_BUILD_BEAT_RISE_FRAMES + 4, authoredBeat, page.endFrame).intensity).toBe(1);
    expect(evaluatePresentationBuildBeat(authoredBeat.startFrame + PRESENTATION_BUILD_BEAT_TOTAL_FRAMES + 2, authoredBeat, page.endFrame).active).toBe(false);

    // After the last reveal (+ fade), two frames 2 s apart render identically.
    const lastReveal = Math.max(...[...revealFrames].filter((f) => f < page.endFrame));
    const settledA = lastReveal + PRESENTATION_LINE_REVEAL_FRAMES + 1;
    const settledB = settledA + 60;
    expect(settledB).toBeLessThan(page.endFrame - 6); // before the page exit fade
    const restHtml = renderWithLayout(<PresentationPage page={page} frame={page.startFrame + 30} />, LAYOUTS.youtube_long);
    const settledHtml = renderWithLayout(<PresentationPage page={page} frame={settledA} />, LAYOUTS.youtube_long);
    const settledLaterHtml = renderWithLayout(<PresentationPage page={page} frame={settledB} />, LAYOUTS.youtube_long);
    expect(settledLaterHtml).toBe(settledHtml);

    for (const html of [restHtml, settledHtml]) {
      expect(html).toContain('data-build-beat="none"');
      expect(html).not.toContain('data-line-build-frame="true"');
      expect(html).not.toContain('data-line-build-halo="true"');
    }

    // Zero word-level karaoke highlight, zero active-line background tint, static divider preserved
    for (const html of [restHtml, settledHtml]) {
      expect(html).not.toContain('data-active-line-index');
      expect(html).not.toContain('data-line-state="active"');
      expect(html).not.toContain('linear-gradient');
      expect(html).not.toContain('#EAF7F6');
      expect(html).toMatch(/data-page-divider="true"[^>]*><\/div>/);
    }

    // Fixed coordinates: kicker/title/divider/list boxes never move between reveal states.
    const extractBoxStyles = (html: string) => ({
      kicker: html.match(/data-page-kicker="true"[^>]*style="([^"]+)"/)?.[1],
      title: html.match(/data-page-title="true"[^>]*style="([^"]+)"/)?.[1],
      divider: html.match(/data-page-divider="true"[^>]*style="([^"]+)"/)?.[1],
      list: html.match(/data-page-list="true"[^>]*style="([^"]+)"/)?.[1],
    });
    expect(extractBoxStyles(settledHtml)).toEqual(extractBoxStyles(restHtml));
    expect(settledHtml).toContain('font-weight:700;line-height:1.18;color:#12304A;flex:1');
  });

  it('FX2 1a: split illustrations never drift; panel and image are identical 2 s apart after reveal across PYH-001 16:9 pages', () => {
    const scenes = pyh001Long.scenes as unknown as Scene[];
    const contract = pyh001Long.r5_contract as unknown as R5Contract;
    const repeated = computeRepeatedIllustrationMap(scenes);
    const timeline = planPresentationTimeline(scenes, contract, repeated, 'youtube_long');
    const pages = timeline.filter((seg) => seg.kind === 'page').map((seg) => seg.page);
    expect(pages.length).toBeGreaterThan(5);

    let checkedSplit = false;
    for (const page of pages) {
      expect(computePresentationPageBuildBeats(page, false)).toEqual([]);
      if (!checkedSplit && page.layoutKind === 'split' && page.endFrame - page.startFrame >= 240) {
        checkedSplit = true;
        const fA = page.startFrame + 30;
        const fB = page.startFrame + 120;
        const htmlA = renderWithLayout(<PresentationPage page={page} frame={fA} />, LAYOUTS.youtube_long);
        const htmlB = renderWithLayout(<PresentationPage page={page} frame={fB} />, LAYOUTS.youtube_long);
        expect(htmlA).not.toContain('data-presentation-drift');
        const panel = (html: string) => html.match(/data-page-illustration="true"[^>]*>(?:(?!<\/div>).)*<\/div>/s)?.[0];
        expect(panel(htmlA)).toBeTruthy();
        expect(panel(htmlA)).toBe(panel(htmlB)); // same box, same image, no transform
        expect(panel(htmlA)).not.toMatch(/scale\(|translate\(/);
      }
    }
    expect(checkedSplit).toBe(true);
  });

  it('FX.20 Bug 1: never merges licensed R5 StoryShot (S01->S02), fresh-illustration takeaway (S59->S60), or distinct-illustration scenes (S85-S88)', () => {
    const contract: R5Contract = {
      questions: [{id: 'Q1', text: 'Xử trí nghi phơi nhiễm HIV?', hook_line_id: 'N01', answer_line_ids: ['N01', 'N02', 'N59', 'N60', 'N85', 'N86', 'N87', 'N88']}],
      blocks: [
        {id: 'B1', line_ids: ['N01', 'N02'], question_ids: ['Q1'], takeaway_line_id: 'N02', professional_update: false},
        {id: 'B5', line_ids: ['N59', 'N60'], question_ids: ['Q1'], takeaway_line_id: 'N60', professional_update: false},
        {id: 'B7', line_ids: ['N85', 'N86', 'N87', 'N88'], question_ids: ['Q1'], takeaway_line_id: 'N88', professional_update: false},
      ],
    };

    const scenes: Scene[] = [
      // S01 (whiteboard illustration) -> S02 (licensed assets/r5/ Servier diagram)
      makeScene({
        id: 'S01',
        script_line_id: 'N01',
        start_frame: 0,
        duration_frames: 159,
        on_screen_text: 'Rách bao hay dẫm kim: xử trí sao?',
        narration: 'Bao cao su vừa rách khi bạn đang quan hệ.',
        visual_assets: [{path: 'assets/illustrations/nightstand-clock-decision.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S01_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/nightstand-clock-decision.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 65, actions: [], text_windows: [],
          },
          {
            id: 'S01_SH02', kind: 'story', tier: null, component: 'TakeawayCard',
            asset_paths: ['assets/illustrations/nightstand-clock-decision.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 65, end_frame: 159, actions: [],
            text_windows: [{kind: 'question', text: 'Rách bao hay dẫm kim: xử trí sao?', claim_ids: [], exception_reason: null, start_frame: 65, end_frame: 159}],
          },
        ],
      }),
      makeScene({
        id: 'S02',
        script_line_id: 'N02',
        start_frame: 159,
        duration_frames: 123,
        on_screen_text: 'Hàng rào bề mặt da → Vị trí tiếp xúc',
        narration: 'Vi rút có vào cơ thể qua chỗ vừa tiếp xúc không?',
        visual_assets: [{path: 'assets/r5/servier-skin-cross-section.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S02_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/r5/servier-skin-cross-section.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 123, actions: [],
            text_windows: [{kind: 'label', text: 'Hàng rào bề mặt', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 123}],
          },
        ],
      }),
      // S59 -> S60 (trailing takeaway with its own fresh illustration medicine-28day-pack.png)
      makeScene({
        id: 'S59',
        script_line_id: 'N59',
        start_frame: 282,
        duration_frames: 121,
        on_screen_text: 'Qua 72 giờ: vẫn đi khám để theo dõi',
        narration: 'Qua mốc đó, vẫn đi khám. Hướng dẫn không khuyên bắt đầu PEP thường quy lúc này.',
        visual_assets: [{path: 'assets/illustrations/s55-after-window-clinic-visit.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S59_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/s55-after-window-clinic-visit.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 121, actions: [], text_windows: [],
          },
        ],
      }),
      makeScene({
        id: 'S60',
        script_line_id: 'N60',
        start_frame: 403,
        duration_frames: 116,
        on_screen_text: 'Uống theo đơn đủ 28 ngày liên tục.',
        narration: 'Nếu được kê thuốc, uống mỗi ngày theo đơn, đủ hai mươi tám ngày liên tục.',
        visual_assets: [{path: 'assets/illustrations/medicine-28day-pack.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S60_SH01', kind: 'recap', tier: null, component: 'TakeawayCard',
            asset_paths: ['assets/illustrations/medicine-28day-pack.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 116, actions: [],
            text_windows: [{kind: 'takeaway', text: 'Uống theo đơn đủ 28 ngày liên tục.', claim_ids: ['C01'], exception_reason: null, start_frame: 0, end_frame: 116}],
          },
        ],
      }),
      // S85..S88 (each has its own distinct fresh illustration and scene title)
      makeScene({
        id: 'S85',
        script_line_id: 'N85',
        start_frame: 519,
        duration_frames: 96,
        on_screen_text: 'Quá mốc 72 giờ: bạn vẫn cần đi khám',
        narration: 'Nếu đã quá mốc bảy mươi hai giờ, bạn vẫn cần đi khám.',
        visual_assets: [{path: 'assets/illustrations/s81-summary-followup-desk.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S85_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/s81-summary-followup-desk.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 96, actions: [], text_windows: [],
          },
        ],
      }),
      makeScene({
        id: 'S86',
        script_line_id: 'N86',
        start_frame: 615,
        duration_frames: 122,
        on_screen_text: 'Được kê đơn: uống mỗi ngày đủ 28 ngày',
        narration: 'Nếu được kê thuốc, hãy uống theo đơn mỗi ngày, đủ hai mươi tám ngày liên tục.',
        visual_assets: [{path: 'assets/illustrations/s80-summary-28day-water.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S86_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/s80-summary-28day-water.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 122, actions: [], text_windows: [],
          },
        ],
      }),
      makeScene({
        id: 'S87',
        script_line_id: 'N87',
        start_frame: 737,
        duration_frames: 86,
        on_screen_text: 'Hỏi bác sĩ lịch cần quay lại xét nghiệm',
        narration: 'Trước khi về, hỏi bác sĩ khi nào cần xét nghiệm lại.',
        visual_assets: [{path: 'assets/illustrations/s77-doctor-questions-card.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S87_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/s77-doctor-questions-card.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 86, actions: [], text_windows: [],
          },
        ],
      }),
      makeScene({
        id: 'S88',
        script_line_id: 'N88',
        start_frame: 823,
        duration_frames: 121,
        on_screen_text: 'Lưu điều cần kể và câu hỏi khi đi khám',
        narration: 'Bạn có thể lưu lại những điều cần kể và câu hỏi muốn mang theo khi đi khám.',
        visual_assets: [{path: 'assets/illustrations/s88-save-checklist-bookmark.png', role: 'whiteboard'}],
        resolved_shots: [
          {
            id: 'S88_SH01', kind: 'story', tier: null, component: 'StoryShot',
            asset_paths: ['assets/illustrations/s88-save-checklist-bookmark.png'], question_ids: ['Q1'],
            long_shot_reason: null, start_frame: 0, end_frame: 121, actions: [], text_windows: [],
          },
        ],
      }),
    ];

    const repeated = computeRepeatedIllustrationMap(scenes);
    const timeline = planPresentationTimeline(scenes, contract, repeated, 'youtube_long');

    // S01 is its own page; S02 renders intact as a licensed StoryShot scene_slice (never merged into S01).
    expect(timeline[0].kind).toBe('page');
    expect(timeline[1].kind).toBe('scene_slice');
    if (timeline[1].kind === 'scene_slice') {
      expect(timeline[1].scene.id).toBe('S02');
      expect(timeline[1].shotIds).toEqual(['S02_SH01']);
    }

    // S59, S60, S85, S86, S87, S88 are ALL separate single-scene pages with their own title, illustration, and non-empty card.
    const pagesByScene = new Map(
      timeline
        .filter((seg): seg is Extract<typeof seg, {kind: 'page'}> => seg.kind === 'page')
        .map((seg) => [seg.page.sceneSlices.map((sl) => sl.scene.id).join('+'), seg.page]),
    );
    for (const [sid, expectedIllus, expectedTitle] of [
      ['S59', 'assets/illustrations/s55-after-window-clinic-visit.png', 'Qua 72 giờ: vẫn đi khám để theo dõi'],
      ['S60', 'assets/illustrations/medicine-28day-pack.png', 'Uống theo đơn đủ 28 ngày liên tục.'],
      ['S85', 'assets/illustrations/s81-summary-followup-desk.png', 'Quá mốc 72 giờ: bạn vẫn cần đi khám'],
      ['S86', 'assets/illustrations/s80-summary-28day-water.png', 'Được kê đơn: uống mỗi ngày đủ 28 ngày'],
      ['S87', 'assets/illustrations/s77-doctor-questions-card.png', 'Hỏi bác sĩ lịch cần quay lại xét nghiệm'],
      ['S88', 'assets/illustrations/s88-save-checklist-bookmark.png', 'Lưu điều cần kể và câu hỏi khi đi khám'],
    ] as const) {
      const page = pagesByScene.get(sid);
      expect(page, `Expected ${sid} to be its own page`).toBeDefined();
      expect(page!.illustrationPath).toBe(expectedIllus);
      expect(page!.title).toBe(expectedTitle);
      expect(page!.lines.length).toBeGreaterThanOrEqual(1);
      const html = renderWithLayout(<PresentationPage page={page!} frame={page!.startFrame + 15} />, LAYOUTS.youtube_long);
      expect(html).toContain(expectedTitle);
      expect(html).toContain(expectedIllus);
      expect(html).not.toContain('data-revealed-count="0"');
    }
  });

  it('FX.20 Bug 3: keeps 9:16 portrait header, title, split image, cards, and footer strictly inside the vertical safe zone', () => {
    const safe = shortsContentSafeBox(LAYOUTS.vertical_clip);
    const portraitCases = [
      {layoutKind: 'split' as const, withFooter: false},
      {layoutKind: 'split' as const, withFooter: true},
      {layoutKind: 'list' as const, withFooter: false},
      {layoutKind: 'list' as const, withFooter: true},
    ];
    for (const {layoutKind, withFooter} of portraitCases) {
      const geom = computePresentationPageGeometry(LAYOUTS.vertical_clip, {
        layoutKind,
        title: 'Quá mốc 72 giờ: bạn vẫn cần đi khám',
        lines: [{id: 'L1', text: 'Nếu đã quá mốc 72 giờ, bạn vẫn cần đi khám.', revealFrame: 0, endFrame: 96, kind: 'point', sceneId: 'S85'}],
        mascotPath: null,
        takeawayFooter: withFooter ? {text: 'Đi khám sớm để được bác sĩ đánh giá.', revealFrame: 30, sceneId: 'S85'} : null,
        sceneSlices: [],
      });
      // Top header clears 15% (288px) safe margin
      expect(geom.kickerBox.top).toBeGreaterThanOrEqual(SHORTS_TOP_SAFE_MARGIN);
      expect(geom.titleBox.top).toBeGreaterThanOrEqual(geom.kickerBox.top + geom.kickerBox.height);
      expect(geom.dividerBox.top).toBeGreaterThanOrEqual(geom.titleBox.top + geom.titleBox.height);
      // Every box clears left (60px) and right (148px) action-rail safe margins and stays above captions
      const allBoxes = [
        geom.kickerBox,
        geom.titleBox,
        geom.dividerBox,
        geom.listBox,
        ...(geom.splitImageBox ? [geom.splitImageBox] : []),
        ...(geom.footerBox ? [geom.footerBox] : []),
      ];
      for (const box of allBoxes) {
        expect(box.left).toBeGreaterThanOrEqual(SHORTS_LEFT_SAFE_MARGIN);
        expect(LAYOUTS.vertical_clip.frame.width - (box.left + box.width)).toBeGreaterThanOrEqual(SHORTS_RIGHT_SAFE_MARGIN);
        expect(box.top).toBeGreaterThanOrEqual(safe.top);
        expect(box.top + box.height).toBeLessThanOrEqual(safe.top + safe.height);
      }
    }
  });
});
