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
  PRESENTATION_MIN_BODY_FONT_16X9,
  PRESENTATION_MIN_BODY_FONT_9X16,
  PRESENTATION_MIN_SECONDARY_FONT_16X9,
  PRESENTATION_MIN_TITLE_FONT_16X9,
  PresentationPage,
  resolveEffectivePresentationFooter,
} from './PresentationPage';
import {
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
});
