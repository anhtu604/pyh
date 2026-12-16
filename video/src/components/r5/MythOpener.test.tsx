import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {boxesIntersect, LAYOUTS, shortsContentSafeBox, type Box} from '../../layout';
import {ResolvedR5ShotSchema, type ResolvedR5Shot, type Scene} from '../../types';
import {
  computeMythOpenerGeometry,
  MYTH_BADGE_LABEL,
  MYTH_STAMP_LABEL,
  MythOpener,
  normalizeMythQuoteText,
  resolveMythQuoteText,
  resolveMythStampFrame,
} from './MythOpener';
import {isPageableR5Shot} from './presentationPages';
import {r5PortraitCaptionZones} from './ScaleChain';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 0,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 120}),
}));

const makeMythShot = (overrides: Partial<ResolvedR5Shot> = {}): ResolvedR5Shot =>
  ResolvedR5ShotSchema.parse({
    id: 'S01_SH01',
    kind: 'story',
    tier: null,
    component: 'MythOpener',
    asset_paths: [],
    question_ids: ['Q1'],
    start_frame: 0,
    end_frame: 120,
    actions: [],
    text_windows: [
      {
        kind: 'label',
        text: 'Nuốt than vào là hút sạch độc trong người',
        claim_ids: [],
        start_frame: 0,
        end_frame: 120,
      },
    ],
    ...overrides,
  });

const boxContains = (outer: Box, inner: Box): boolean =>
  inner.left >= outer.left &&
  inner.top >= outer.top &&
  inner.left + inner.width <= outer.left + outer.width &&
  inner.top + inner.height <= outer.top + outer.height;

describe('MythOpener', () => {
  it('normalizes quoted myth strings and resolves bubble text from non-credit windows', () => {
    expect(normalizeMythQuoteText('  “Nuốt than vào là hút sạch độc trong người”  ')).toBe(
      'Nuốt than vào là hút sạch độc trong người',
    );
    expect(normalizeMythQuoteText('"Uống nước chanh buổi sáng chữa ung thư"')).toBe(
      'Uống nước chanh buổi sáng chữa ung thư',
    );
    const shot = makeMythShot();
    expect(resolveMythQuoteText(shot)).toBe('Nuốt than vào là hút sạch độc trong người');
  });

  it('fails closed when MythOpener has no non-empty quote text_window', () => {
    const emptyShot = makeMythShot({text_windows: []});
    expect(() =>
      computeMythOpenerGeometry({shot: emptyShot, layout: LAYOUTS.youtube_long, frame: 10}),
    ).toThrow(/MythOpener.*text_window/i);
  });

  it('resolves stampFrame from explicit mid-shot stamp action or default 62% offset', () => {
    const defaultShot = makeMythShot({start_frame: 0, end_frame: 120, actions: []});
    expect(resolveMythStampFrame(defaultShot)).toBe(74);

    const actionShot = makeMythShot({
      start_frame: 0,
      end_frame: 120,
      actions: [
        {
          actor: 'dau_sai',
          compartment: 'bong_bong_meo_sai',
          change: 'dong_dau_sai',
          outcome: 'bac_bo_meo_sai',
          start_frame: 66,
          end_frame: 120,
        },
      ],
    });
    expect(resolveMythStampFrame(actionShot)).toBe(66);
  });

  it('renders before stampFrame without SAI, slams SAI at stampFrame, and holds through end', () => {
    const shot = makeMythShot({start_frame: 0, end_frame: 120});
    const stampFrame = resolveMythStampFrame(shot);

    const beforeHtml = renderToStaticMarkup(
      <MythOpener shot={shot} layout={LAYOUTS.youtube_long} stampFrame={stampFrame} frame={20} />,
    );
    expect(beforeHtml).toContain('data-r5-component="MythOpener"');
    expect(beforeHtml).toContain('data-myth-stamped="false"');
    expect(beforeHtml).toContain('data-character-reaction="telling_tip"');
    expect(beforeHtml).toContain(MYTH_BADGE_LABEL);
    expect(beforeHtml).toContain('“Nuốt than vào là hút sạch độc trong người”');
    expect(beforeHtml).not.toContain('data-myth-stamp="true"');
    expect(beforeHtml).not.toContain('data-myth-crossout="true"');

    const atStampHtml = renderToStaticMarkup(
      <MythOpener shot={shot} layout={LAYOUTS.youtube_long} stampFrame={stampFrame} frame={stampFrame} />,
    );
    expect(atStampHtml).toContain('data-myth-stamped="true"');
    expect(atStampHtml).toContain('data-character-reaction="startled"');
    expect(atStampHtml).toContain('data-myth-stamp="true"');
    expect(atStampHtml).toContain('data-myth-crossout="true"');
    expect(atStampHtml).toContain(MYTH_STAMP_LABEL);

    const endGeom = computeMythOpenerGeometry({
      shot,
      layout: LAYOUTS.youtube_long,
      stampFrame,
      frame: 119,
    });
    expect(endGeom.stamped).toBe(true);
    expect(endGeom.stampOpacity).toBe(1);
    expect(endGeom.stampScale).toBe(1);
    expect(endGeom.slashProgress).toBe(1);
  });

  it.each(['youtube_long', 'vertical_clip', 'vertical_full'] as const)(
    'keeps character, bubble, and SAI stamp inside safe bounds with no overlap for %s',
    (profile) => {
      const layout = LAYOUTS[profile];
      const shot = makeMythShot();
      const geom = computeMythOpenerGeometry({shot, layout, stampFrame: 70, frame: 95});

      expect(boxContains(geom.safeBox, geom.bubbleBox)).toBe(true);
      expect(boxContains(geom.safeBox, geom.characterBox)).toBe(true);
      expect(boxContains(geom.bubbleBox, geom.stampBox)).toBe(true);
      expect(boxesIntersect(geom.characterBox, geom.bubbleBox)).toBe(false);

      if (profile !== 'youtube_long') {
        expect(geom.portrait).toBe(true);
        const shortsSafe = shortsContentSafeBox(layout);
        expect(boxContains(shortsSafe, geom.bubbleBox)).toBe(true);
        expect(boxContains(shortsSafe, geom.characterBox)).toBe(true);
        for (const captionZone of r5PortraitCaptionZones(layout)) {
          expect(boxesIntersect(geom.bubbleBox, captionZone)).toBe(false);
          expect(boxesIntersect(geom.characterBox, captionZone)).toBe(false);
          expect(boxesIntersect(geom.stampBox, captionZone)).toBe(false);
        }
      } else {
        expect(geom.portrait).toBe(false);
      }
    },
  );

  it('never gets merged into a PresentationPage (isPageableR5Shot returns false)', () => {
    const shot = makeMythShot();
    const scene: Scene = {
      id: 'S01',
      start_frame: 0,
      duration_frames: 120,
      narration: 'Mẹo truyền miệng: “Nuốt than vào là hút sạch độc trong người”',
      visual: 'whiteboard',
      visual_assets: [],
      resolved_shots: [shot],
    };
    expect(isPageableR5Shot(scene, shot)).toBe(false);
  });
});
