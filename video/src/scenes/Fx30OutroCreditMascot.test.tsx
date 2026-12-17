/**
 * FX.30 regression tests (2026-12-17, PYH-006 `nghi-phoi-nhiem-hiv-rach-bao-cao-su-dam-kim-tiem-72-gio-vang` rev 001):
 * - PR5-09: `brand_outro` S89 renders declared CreditCard & `kind: 'credit'` attribution at 438.5s, 440.2s, 440.8s
 *   without overlapping PYH logo, CTA buttons, or mascot.
 * - PR5-11: 9:16 vertical clip CL01 hook S90 (1.5s) and outro S91 (61.0s) render their declared `role: 'mascot'`
 *   assets cleanly inside the 9:16 safe zone without colliding with illustrations, cards, or captions.
 */
import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import pyh006S89 from '../__fixtures__/fx30/pyh006-s89-16x9.json';
import pyh006Cl01 from '../__fixtures__/fx30/pyh006-cl01-s90-s91-9x16.json';
import {collectVideoCreditAssets} from '../HealthVideo';
import {
  boxesIntersect,
  LAYOUTS,
  LayoutContext,
  SHORTS_LEFT_SAFE_MARGIN,
  SHORTS_RIGHT_SAFE_MARGIN,
  SHORTS_TOP_SAFE_MARGIN,
  shortsCaptionSafeBox,
  shortsContentSafeBox,
  type Box,
} from '../layout';
import {parseRenderInput} from '../types';
import {validateRenderInput} from '../validation/validateRenderInput';
import {
  computePresentationPageGeometry,
  PresentationPage,
} from '../components/r5/PresentationPage';
import {planPresentationTimeline} from '../components/r5/presentationPages';
import {DEFAULT_OUTRO_CREDITS, OutroScene} from './OutroScene';
import {
  computeR5BrandOutroGeometry,
  computeRepeatedIllustrationMap,
  R5ShotScene,
} from './R5ShotScene';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  interpolate: () => 1,
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 179,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 255}),
}));

const assertDisjointPairwise = (boxes: ReadonlyArray<readonly [string, Box]>): void => {
  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      expect(
        boxesIntersect(boxes[i][1], boxes[j][1]),
        `${boxes[i][0]} overlaps ${boxes[j][0]}`,
      ).toBe(false);
    }
  }
};

const assertInsideBox = (inner: Box, outer: Box, label: string): void => {
  expect(inner.left, `${label}.left`).toBeGreaterThanOrEqual(outer.left);
  expect(inner.top, `${label}.top`).toBeGreaterThanOrEqual(outer.top);
  expect(inner.left + inner.width, `${label}.right`).toBeLessThanOrEqual(outer.left + outer.width);
  expect(inner.top + inner.height, `${label}.bottom`).toBeLessThanOrEqual(outer.top + outer.height);
};

describe('FX.30 PYH-006 (2026-12-17): PR5-09 S89 brand_outro CreditCard & PR5-11 CL01 9:16 mascot', () => {
  const EXPECTED_CREDIT =
    'Hình y khoa: Servier Medical Art (CC BY 4.0, https://smart.servier.com/); NIAID Visual & Medical Arts (Public Domain, https://bioart.niaid.nih.gov/).';

  it('PR5-09: renders S89 declared credit text at 438.5s, 440.2s, and 440.8s without overlapping logo or mascot', () => {
    expect(validateRenderInput(pyh006S89, 'pyh006-s89-16x9.json')).toEqual({ok: true, issues: []});
    const parsed = parseRenderInput(pyh006S89);
    const [s89] = parsed.scenes;
    expect(s89.id).toBe('S89');
    expect(s89.start_frame).toBe(12976);
    expect(s89.duration_frames).toBe(255);

    const repeated = computeRepeatedIllustrationMap(parsed.scenes);
    const timeline = planPresentationTimeline(parsed.scenes, parsed.r5_contract, repeated, parsed.format_profile);
    expect(timeline).toHaveLength(1);
    expect(timeline[0].kind).toBe('scene_slice');

    const creditAssets = collectVideoCreditAssets({
      r5_assets: parsed.r5_assets,
      scenes: parsed.scenes,
      audio_file: parsed.audio_file,
    });

    const renderAtVideoSeconds = (seconds: number): string => {
      const localFrame = Math.round(seconds * 30) - s89.start_frame;
      return renderToStaticMarkup(
        <LayoutContext.Provider value={LAYOUTS.youtube_long}>
          <R5ShotScene
            scene={s89}
            r5Contract={parsed.r5_contract}
            assets={parsed.r5_assets}
            creditAssets={creditAssets}
            frame={localFrame}
          />
        </LayoutContext.Provider>,
      );
    };

    // Before S89_SH03 begins (433.0s -> local frame 14 inside S89_SH01 StoryShot): no premature credit card.
    const beforeCreditHtml = renderAtVideoSeconds(433.0);
    expect(beforeCreditHtml).toContain('data-r5-component="StoryShot"');
    expect(beforeCreditHtml).not.toContain('data-credit-window-text="true"');
    expect(beforeCreditHtml).not.toContain('data-r5-outro-credit="true"');

    // 438.5s -> global 13155, local frame 179 (inside S89_SH03 CreditCard): shows declared credit text + asset cards.
    const html438_5 = renderAtVideoSeconds(438.5);
    expect(html438_5).toContain('data-r5-component="CreditCard"');
    expect(html438_5).toContain('data-credit-window-text="true"');
    expect(html438_5).toContain('Servier Medical Art');
    expect(html438_5).toContain('CC BY 4.0');
    expect(html438_5).toContain('NIAID Visual &amp; Medical Arts');
    expect(html438_5).toContain('Public Domain');

    // 439.1s (authored "Cảm ơn bạn" onset), 440.2s, and 440.8s (R5BrandOutroCard tail):
    // PYH brand card + mascot + declared credit strip all remain visible together with zero ghost overlap.
    for (const sec of [439.1, 440.2, 440.8]) {
      const html = renderAtVideoSeconds(sec);
      expect(html, `brand outro at ${sec}s`).toContain('data-r5-brand-outro="true"');
      expect(html, `PYH logo at ${sec}s`).toContain('data-r5-outro-logo="true"');
      expect(html, `mascot at ${sec}s`).toContain('data-r5-outro-mascot="true"');
      expect(html, `credit bar at ${sec}s`).toContain('data-r5-outro-credit="true"');
      expect(html, `Servier CC BY 4.0 at ${sec}s`).toContain('Servier Medical Art (CC BY 4.0');
      expect(html, `NIAID Public Domain at ${sec}s`).toContain('NIAID Visual &amp; Medical Arts (Public Domain');
    }

    // Geometry check: 16:9 brand outro logo/CTA column, mascot, and credit bar are pairwise disjoint inside >= 60px margins.
    const geom16x9 = computeR5BrandOutroGeometry(LAYOUTS.youtube_long, true, true);
    expect(geom16x9.mascotBox).not.toBeNull();
    expect(geom16x9.creditBox).not.toBeNull();
    const safe16x9: Box = {left: 60, top: 60, width: 1920 - 120, height: 1080 - 120};
    assertInsideBox(geom16x9.contentBox, safe16x9, 'outro.contentBox');
    assertInsideBox(geom16x9.mascotBox!, safe16x9, 'outro.mascotBox');
    assertInsideBox(geom16x9.creditBox!, safe16x9, 'outro.creditBox');
    assertDisjointPairwise([
      ['contentBox', geom16x9.contentBox],
      ['mascotBox', geom16x9.mascotBox!],
      ['creditBox', geom16x9.creditBox!],
    ]);

    // Legacy non-R5 OutroScene also honors declared credit windows when present and keeps fallback when absent.
    const legacyDeclared = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <OutroScene scene={s89} />
      </LayoutContext.Provider>,
    );
    expect(legacyDeclared).toContain('data-outro-credits="true"');
    expect(legacyDeclared).toContain(EXPECTED_CREDIT.replace(/&/g, '&amp;'));

    const legacyFallback = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <OutroScene scene={{...s89, resolved_shots: undefined, shots: undefined}} />
      </LayoutContext.Provider>,
    );
    expect(legacyFallback).toContain(DEFAULT_OUTRO_CREDITS);
  });

  it('PR5-11: renders declared mascot on 9:16 CL01 hook S90 (1.5s) and outro S91 (61.0s) inside vertical safe zone', () => {
    expect(validateRenderInput(pyh006Cl01, 'pyh006-cl01-s90-s91-9x16.json')).toEqual({ok: true, issues: []});
    const parsed = parseRenderInput(pyh006Cl01);
    const repeated = computeRepeatedIllustrationMap(parsed.scenes);
    const timeline = planPresentationTimeline(parsed.scenes, parsed.r5_contract, repeated, parsed.format_profile);
    const pages = timeline
      .filter((seg): seg is Extract<typeof seg, {kind: 'page'}> => seg.kind === 'page')
      .map((seg) => seg.page);

    const s90Page = pages.find((p) => p.sceneSlices.some((sl) => sl.scene.id === 'S90'));
    const s91Page = pages.find((p) => p.sceneSlices.some((sl) => sl.scene.id === 'S91'));
    expect(s90Page, 'Expected PresentationPage for CL01 hook S90').toBeDefined();
    expect(s91Page, 'Expected PresentationPage for CL01 outro S91').toBeDefined();
    expect(s90Page!.id).not.toBe(s91Page!.id);
    expect(s90Page!.layoutKind).toBe('split');
    expect(s91Page!.layoutKind).toBe('list');

    const safe = shortsContentSafeBox(LAYOUTS.vertical_clip);
    const capNoMascot = shortsCaptionSafeBox(LAYOUTS.vertical_clip, false);
    const capWithMascot = shortsCaptionSafeBox(LAYOUTS.vertical_clip, true);

    // CL01 S90 hook at 1.5s (frame 45): split layout with illustration + question card + thinking mascot.
    const s90Frame = Math.round(1.5 * 30); // frame 45
    const s90Html = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <PresentationPage page={s90Page!} frame={s90Frame} />
      </LayoutContext.Provider>,
    );
    expect(s90Html).toContain('data-layout="9:16"');
    expect(s90Html).toContain('data-page-mascot="true"');
    expect(s90Html).toContain('data-mascot-path="assets/brand/thinking.png"');
    expect(s90Html).toContain('data-mascot-pose="thinking"');
    expect(s90Html).toContain('static://assets/brand/thinking.png');
    expect(s90Html).toContain('data-page-illustration="true"');

    const s90Geom = computePresentationPageGeometry(LAYOUTS.vertical_clip, s90Page!);
    expect(s90Geom.mascotBox).not.toBeNull();
    expect(s90Geom.mascotBox!.width / LAYOUTS.vertical_clip.frame.width).toBeLessThanOrEqual(0.28);
    assertInsideBox(s90Geom.mascotBox!, safe, 'S90.mascotBox');
    expect(s90Geom.mascotBox!.left).toBeGreaterThanOrEqual(SHORTS_LEFT_SAFE_MARGIN);
    expect(LAYOUTS.vertical_clip.frame.width - (s90Geom.mascotBox!.left + s90Geom.mascotBox!.width))
      .toBeGreaterThanOrEqual(SHORTS_RIGHT_SAFE_MARGIN);
    expect(s90Geom.mascotBox!.top).toBeGreaterThanOrEqual(SHORTS_TOP_SAFE_MARGIN);
    assertDisjointPairwise([
      ['kickerBox', s90Geom.kickerBox],
      ['titleBox', s90Geom.titleBox],
      ['dividerBox', s90Geom.dividerBox],
      ['splitImageBox', s90Geom.splitImageBox!],
      ['listBox', s90Geom.listBox],
      ['mascotBox', s90Geom.mascotBox!],
      ['capNoMascot', capNoMascot],
    ]);
    expect(boxesIntersect(s90Geom.mascotBox!, capWithMascot)).toBe(false);

    // CL01 S91 outro at 61.0s (frame 1830, local 86): list layout with takeaway card + point_up mascot filling center cleanly.
    const s91Frame = Math.round(61.0 * 30); // frame 1830
    const s91Html = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <PresentationPage page={s91Page!} frame={s91Frame} />
      </LayoutContext.Provider>,
    );
    expect(s91Html).toContain('data-layout="9:16"');
    expect(s91Html).toContain('data-page-mascot="true"');
    expect(s91Html).toContain('data-mascot-path="assets/brand/point_up.png"');
    expect(s91Html).toContain('data-mascot-pose="point_up"');
    expect(s91Html).toContain('static://assets/brand/point_up.png');
    expect(s91Html).toContain('Đi đánh giá ngay, đừng chờ sốt.');

    const s91Geom = computePresentationPageGeometry(LAYOUTS.vertical_clip, s91Page!);
    expect(s91Geom.mascotBox).not.toBeNull();
    expect(s91Geom.mascotBox!.width / LAYOUTS.vertical_clip.frame.width).toBeLessThanOrEqual(0.28);
    expect(s91Geom.mascotBox!.height).toBeGreaterThanOrEqual(240);
    assertInsideBox(s91Geom.mascotBox!, safe, 'S91.mascotBox');
    assertDisjointPairwise([
      ['kickerBox', s91Geom.kickerBox],
      ['titleBox', s91Geom.titleBox],
      ['dividerBox', s91Geom.dividerBox],
      ['listBox', s91Geom.listBox],
      ['mascotBox', s91Geom.mascotBox!],
      ['capNoMascot', capNoMascot],
    ]);
    expect(boxesIntersect(s91Geom.mascotBox!, capWithMascot)).toBe(false);
  });
});
