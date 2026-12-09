import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import pyh001Long from '../../__fixtures__/3d45/pyh001-16x9.json';
import pyh001Portrait from '../../__fixtures__/3d45/pyh001-cl01-9x16.json';
import {LAYOUTS, LayoutContext} from '../../layout';
import {computeRepeatedIllustrationMap} from '../../scenes/R5ShotScene';
import type {R5Contract, Scene} from '../../types';
import {formatDisplayText} from './displayText';
import {PresentationPage, resolveEffectivePresentationFooter} from './PresentationPage';
import {doesPresentationPageFit} from './presentationPageMetrics';
import {
  MIN_PRESENTATION_PAGE_FRAMES,
  planPresentationTimeline,
  type PresentationPageModel,
} from './presentationPages';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 0,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080}),
}));

const splitSentences = (narration: string | null | undefined): string[] =>
  (narration ?? '')
    .replace(/\s+/g, ' ')
    .trim()
    .split(/(?<=[.!?])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

const normalizeForCompare = (text: string): string =>
  formatDisplayText(text).replace(/\s+/g, ' ').trim().toLocaleLowerCase('vi-VN');

const isExistingStoryboardText = (cardText: string, scene: Scene): boolean => {
  const normCard = normalizeForCompare(cardText);
  const candidates: string[] = [];
  if (scene.on_screen_text) candidates.push(scene.on_screen_text);
  for (const sh of scene.resolved_shots ?? []) {
    for (const tw of sh.text_windows) {
      candidates.push(tw.text);
    }
  }
  return candidates.some((c) => normalizeForCompare(c) === normCard);
};

const isProperSentencePrefix = (cardText: string, scene: Scene): string | null => {
  if (isExistingStoryboardText(cardText, scene)) return null;
  const normCard = normalizeForCompare(cardText).replace(/[.!?…]+$/u, '').trim();
  if (!normCard) return null;
  for (const rawSentence of splitSentences(scene.narration)) {
    const normSentence = normalizeForCompare(rawSentence).replace(/[.!?…]+$/u, '').trim();
    if (
      normSentence.length > normCard.length + 2 &&
      normSentence.startsWith(normCard) &&
      /^[\s,;—–:-]/u.test(normSentence.slice(normCard.length))
    ) {
      return rawSentence;
    }
  }
  return null;
};

const extractPages = (
  scenes: readonly Scene[],
  contract: R5Contract | null | undefined,
  formatProfile: 'youtube_long' | 'vertical_clip',
): PresentationPageModel[] => {
  const repeated = computeRepeatedIllustrationMap(scenes);
  const timeline = planPresentationTimeline(scenes, contract, repeated, formatProfile);
  return timeline
    .filter((seg): seg is {kind: 'page'; page: PresentationPageModel} => seg.kind === 'page')
    .map((seg) => seg.page);
};

describe('3D.45 page-fit and full-sentence invariants', () => {
  it('fits every PYH-001 16:9 page inside listBox.height with zero half-sentence truncation (including S32, S35, S41-S43)', () => {
    const scenes = pyh001Long.scenes as unknown as Scene[];
    const contract = pyh001Long.r5_contract as unknown as R5Contract;
    const sceneById = new Map(scenes.map((s) => [s.id, s]));
    const pages = extractPages(scenes, contract, 'youtube_long');

    const overflows: string[] = [];
    const prefixes: string[] = [];

    for (const page of pages) {
      const effectiveFooter = resolveEffectivePresentationFooter(page, false);
      const fit = doesPresentationPageFit(
        page.lines.map((l) => l.text),
        false,
        page.layoutKind,
        Boolean(effectiveFooter),
      );
      if (!fit.fits) {
        overflows.push(
          `${page.id} (${page.layoutKind}, lines=${page.lines.length}): est=${fit.estimatedHeight}px > avail=${fit.availableHeight}px`,
        );
      }
      for (const line of page.lines) {
        const sc = sceneById.get(line.sceneId);
        if (!sc) continue;
        const truncatedFrom = isProperSentencePrefix(line.text, sc);
        if (truncatedFrom) {
          prefixes.push(`${page.id} [${line.sceneId}]: "${line.text}" <PREFIX OF> "${truncatedFrom}"`);
        }
      }
    }

    expect(overflows).toEqual([]);
    expect(prefixes).toEqual([]);

    // Round 2 invariants on PYH-001 16:9:
    // 1) Every page holds >= 8s (MIN_PRESENTATION_PAGE_FRAMES = 240 frames); zero <8s fragments (e.g. S33, S34).
    const tooShort = pages
      .filter((p) => p.endFrame - p.startFrame < MIN_PRESENTATION_PAGE_FRAMES)
      .map((p) => `${p.id}: ${((p.endFrame - p.startFrame) / 30).toFixed(1)}s`);
    expect(tooShort).toEqual([]);

    // 2) Total `list` (text-only) duration must NOT exceed master baseline (S36 = 329 frames = 10.97s).
    const listFrames = pages
      .filter((p) => p.layoutKind === 'list')
      .reduce((acc, p) => acc + (p.endFrame - p.startFrame), 0);
    expect(listFrames).toBeLessThanOrEqual(329);

    // Explicit regression assertions on S32-S33 (giấy bảo hành / nấu cháo), S34, S35, S41-S43
    const s32To33Pages = pages.filter((p) =>
      p.sceneSlices.some((s) => ['S32', 'S33'].includes(s.scene.id)),
    );
    expect(s32To33Pages.length).toBeGreaterThanOrEqual(1);
    for (const p of s32To33Pages) {
      expect(p.layoutKind).toBe('split');
      expect(p.illustrationPath).toBeTruthy();
      expect(p.endFrame - p.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
    }
    const s32Lines = s32To33Pages.flatMap((p) => p.lines.filter((l) => l.sceneId === 'S32'));
    for (const l of s32Lines) {
      if (l.text.includes('giấy bảo hành')) {
        expect(l.text).toContain('mượn đầu heo nấu cháo');
      }
    }

    const s41To43Pages = pages.filter((p) =>
      p.sceneSlices.some((s) => ['S41', 'S42', 'S43'].includes(s.scene.id)),
    );
    expect(s41To43Pages.length).toBeGreaterThanOrEqual(2);
    for (const p of s41To43Pages) {
      expect(p.layoutKind).toBe('split');
      expect(p.illustrationPath).toBeTruthy();
      expect(p.endFrame - p.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
      const fit = doesPresentationPageFit(
        p.lines.map((l) => l.text),
        false,
        p.layoutKind,
        Boolean(resolveEffectivePresentationFooter(p, false)),
      );
      expect(fit.fits).toBe(true);
    }
  });

  it('fits every PYH-001 9:16 page inside listBox.height with zero half-sentence truncation', () => {
    const scenes = pyh001Portrait.scenes as unknown as Scene[];
    const contract = pyh001Portrait.r5_contract as unknown as R5Contract;
    const sceneById = new Map(scenes.map((s) => [s.id, s]));
    const pages = extractPages(scenes, contract, 'vertical_clip');

    const overflows: string[] = [];
    const prefixes: string[] = [];

    for (const page of pages) {
      const effectiveFooter = resolveEffectivePresentationFooter(page, true);
      const fit = doesPresentationPageFit(
        page.lines.map((l) => l.text),
        true,
        page.layoutKind,
        Boolean(effectiveFooter),
      );
      if (!fit.fits) {
        overflows.push(
          `${page.id} (${page.layoutKind}, lines=${page.lines.length}): est=${fit.estimatedHeight}px > avail=${fit.availableHeight}px`,
        );
      }
      for (const line of page.lines) {
        const sc = sceneById.get(line.sceneId);
        if (!sc) continue;
        const truncatedFrom = isProperSentencePrefix(line.text, sc);
        if (truncatedFrom) {
          prefixes.push(`${page.id} [${line.sceneId}]: "${line.text}" <PREFIX OF> "${truncatedFrom}"`);
        }
      }
    }

    expect(overflows).toEqual([]);
    expect(prefixes).toEqual([]);

    // Round 2 invariants on PYH-001 9:16:
    const tooShort = pages
      .filter((p) => p.endFrame - p.startFrame < MIN_PRESENTATION_PAGE_FRAMES)
      .map((p) => `${p.id}: ${((p.endFrame - p.startFrame) / 30).toFixed(1)}s`);
    expect(tooShort).toEqual([]);

    const listFrames = pages
      .filter((p) => p.layoutKind === 'list')
      .reduce((acc, p) => acc + (p.endFrame - p.startFrame), 0);
    expect(listFrames).toBe(0);
  });

  it('synthetic: splits 4 very long cards into >= 2 pages while keeping 3 short cards on 1 page', () => {
    const contract: R5Contract = {
      questions: [{id: 'Q1', text: 'Câu hỏi kiểm tra', hook_line_id: 'N01', answer_line_ids: ['N01', 'N02', 'N03', 'N04']}],
      blocks: [
        {id: 'B1', line_ids: ['N01', 'N02', 'N03', 'N04'], question_ids: ['Q1'], takeaway_line_id: 'N04', professional_update: false},
      ],
    };

    const makeSynthScene = (idx: number, startFrame: number, text: string, withIllus: boolean): Scene => ({
      schema_version: '1.0',
      id: `SY0${idx}`,
      script_line_id: `N0${idx}`,
      start_frame: startFrame,
      duration_frames: 150,
      on_screen_text: text,
      narration: text,
      visual: 'whiteboard',
      visual_assets: withIllus
        ? [{path: 'assets/illustrations/protein-rich-meal-tray.png', role: 'whiteboard'}]
        : [],
      resolved_shots: [
        {
          id: `SY0${idx}_SH01`,
          kind: 'story',
          tier: null,
          component: 'StoryShot',
          asset_paths: withIllus ? ['assets/illustrations/protein-rich-meal-tray.png'] : [],
          question_ids: ['Q1'],
          long_shot_reason: null,
          start_frame: 0,
          end_frame: 150,
          actions: [],
          text_windows: [
            {kind: 'label', text: `Ý ${idx}`, claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 150},
          ],
        },
      ],
    });

    // 4 very long cards in a split layout -> must split into >= 2 pages
    const longScenes: Scene[] = [
      makeSynthScene(
        1,
        0,
        'Tiêu đề chung cho khối dinh dưỡng cần theo dõi sát từng bữa ăn của người bệnh ung thư.',
        true,
      ),
      makeSynthScene(
        2,
        150,
        'Người bệnh cần ưu tiên các món giàu năng lượng và giàu đạm dễ tiêu hóa trước khi nghĩ tới bất kỳ chế độ kiêng khem hà khắc nào ở nhà.',
        false,
      ),
      makeSynthScene(
        3,
        300,
        'Khi sức ăn giảm kéo dài hoặc cân nặng sụt nhanh qua từng tuần, cần báo sớm cho bác sĩ điều trị để rà soát triệu chứng cản trở ăn uống.',
        false,
      ),
      makeSynthScene(
        4,
        450,
        'Không nên tự ý dùng các loại thực phẩm bổ sung quảng cáo đại bổ ngoài thị trường để thay thế thực đơn được đội ngũ y tế xây dựng.',
        false,
      ),
    ];
    // Mark N04 not as takeaway_line_id so all 4 stay cards
    const longContract: R5Contract = {
      ...contract,
      blocks: [{...contract.blocks[0], takeaway_line_id: 'NONE'}],
    };
    const longPages = extractPages(longScenes, longContract, 'youtube_long');
    expect(longPages.length).toBeGreaterThanOrEqual(2);
    for (const p of longPages) {
      expect(p.layoutKind).toBe('split');
      expect(p.illustrationPath).toBeTruthy();
      expect(p.endFrame - p.startFrame).toBeGreaterThanOrEqual(MIN_PRESENTATION_PAGE_FRAMES);
      const fit = doesPresentationPageFit(
        p.lines.map((l) => l.text),
        false,
        p.layoutKind,
        Boolean(p.takeawayFooter),
      );
      expect(fit.fits).toBe(true);
    }

    // 3 short cards in a split layout -> stays 1 page (no over-splitting)
    const shortScenes: Scene[] = [
      makeSynthScene(1, 0, 'Đủ năng lượng và đạm mỗi ngày.', true),
      makeSynthScene(2, 150, 'Rà sớm triệu chứng gây chán ăn.', false),
      makeSynthScene(3, 300, 'Trao đổi trực tiếp với đội điều trị.', false),
    ];
    const shortPages = extractPages(shortScenes, longContract, 'youtube_long');
    expect(shortPages).toHaveLength(1);
    const shortFit = doesPresentationPageFit(
      shortPages[0].lines.map((l) => l.text),
      false,
      shortPages[0].layoutKind,
      Boolean(shortPages[0].takeawayFooter),
    );
    expect(shortFit.fits).toBe(true);
  });

  it('anchors list container to flex-start instead of center-overflowing when an oversized page is passed directly', () => {
    const oversizedPage: PresentationPageModel = {
      id: 'R5_PAGE_OVERFLOW_GUARD',
      layoutKind: 'split',
      startFrame: 0,
      endFrame: 300,
      blockId: 'B1',
      kicker: 'ĐIỂM CHÍNH',
      title: 'Kiểm tra bảo vệ tràn khung',
      illustrationPath: 'assets/illustrations/protein-rich-meal-tray.png',
      mascotPath: null,
      mascotPose: null,
      lines: Array.from({length: 5}, (_, idx) => ({
        id: `ov-${idx}`,
        text: `Dòng kiểm tra số ${idx + 1} rất dài để vượt quá chiều cao khung hiển thị của cột thẻ trình chiếu trong bố cục chia đôi màn hình ngang.`,
        revealFrame: idx * 30,
        endFrame: 300,
        kind: 'point' as const,
        sceneId: 'S01',
      })),
      takeawayFooter: null,
      sceneSlices: [],
      shotIds: [],
    };
    const html = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <PresentationPage page={oversizedPage} frame={250} />
      </LayoutContext.Provider>,
    );
    expect(html).toContain('data-vertical-align="top"');
    expect(html).toContain('justify-content:flex-start');
  });
});
