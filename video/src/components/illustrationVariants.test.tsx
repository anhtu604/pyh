import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  IllustrationImg,
  IllustrationVariantsContext,
  resolveIllustrationPath,
} from './illustrationVariants';
import {VisualAsset} from './VisualAsset';
import {PresentationPage} from './r5/PresentationPage';
import type {PresentationPageModel} from './r5/presentationPages';
import {HealthVideo} from '../HealthVideo';
import {parseRenderInput} from '../types';

vi.mock('remotion', async (original) => ({
  ...await original<typeof import('remotion')>(),
  AbsoluteFill: 'div',
  Audio: 'audio',
  Img: 'img',
  Sequence: 'section',
  interpolate: () => 1,
  spring: () => 1,
  staticFile: (path: string) => path,
  useCurrentFrame: () => 12,
  useVideoConfig: () => ({fps: 30, width: 1080, height: 1920}),
}));

const PARK = 'assets/illustrations/park.png';
const HD = {hd: 'assets/illustrations/park.hd.png', hd_sha256: 'a'.repeat(64)};
const CUT = {cutout: 'assets/illustrations/park.cutout.png', cutout_sha256: 'b'.repeat(64)};

const input = (illustration_variants?: unknown) => ({
  schema_version: '1.0',
  title: 'PYH',
  audio_file: 'audio/silence.wav',
  ...(illustration_variants === undefined ? {} : {illustration_variants}),
  scenes: [{
    schema_version: '1.0',
    id: 'S01', start_frame: 0, duration_frames: 90, narration: 'Nội dung', visual: 'whiteboard',
    visual_assets: [{path: PARK, role: 'whiteboard'}],
  }],
  format_profile: 'vertical_clip',
  width: 1080, height: 1920, fps: 30,
});

describe('illustration side images (3D.57)', () => {
  it('prefers the cutout, then the sharpened copy, else the reviewed original', () => {
    expect(resolveIllustrationPath(PARK, {[PARK]: {...HD, ...CUT}})).toBe('assets/illustrations/park.cutout.png');
    expect(resolveIllustrationPath(PARK, {[PARK]: HD})).toBe('assets/illustrations/park.hd.png');
    expect(resolveIllustrationPath(PARK, {[PARK]: CUT})).toBe('assets/illustrations/park.cutout.png');
    expect(resolveIllustrationPath(PARK, {})).toBe(PARK);
    expect(resolveIllustrationPath(PARK)).toBe(PARK);
    expect(resolveIllustrationPath('assets/brand/welcome.png', {[PARK]: HD})).toBe('assets/brand/welcome.png');
  });

  it('accepts only side images named beside the original and bound by sha256', () => {
    expect(parseRenderInput(input({[PARK]: {...HD, ...CUT}})).illustration_variants).toEqual({[PARK]: {...HD, ...CUT}});
    expect(parseRenderInput(input()).illustration_variants).toBeUndefined();
    for (const bad of [
      {[PARK]: {hd: 'assets/illustrations/other.hd.png', hd_sha256: 'a'.repeat(64)}},
      {[PARK]: {hd: 'assets/illustrations/park.hd.png'}},
      {[PARK]: {}},
      {'assets/brand/welcome.png': {hd: 'assets/brand/welcome.hd.png', hd_sha256: 'a'.repeat(64)}},
      {[PARK]: {...HD, extra: 'x'}},
    ]) {
      expect(() => parseRenderInput(input(bad))).toThrow();
    }
  });

  it('swaps only the image file, keeping the declared box and attributes', () => {
    const element = <IllustrationImg path={PARK} aria-label="PYH whiteboard" style={{width: 900}} />;
    expect(renderToStaticMarkup(element)).toContain(`src="${PARK}"`);
    const swapped = renderToStaticMarkup(
      <IllustrationVariantsContext.Provider value={{[PARK]: HD}}>{element}</IllustrationVariantsContext.Provider>,
    );
    expect(swapped).toContain('src="assets/illustrations/park.hd.png"');
    expect(swapped).toContain('aria-label="PYH whiteboard"');
    expect(swapped).toContain('width:900px');
  });

  it('feeds the render input variants to whiteboard illustrations through HealthVideo', () => {
    const plain = renderToStaticMarkup(<HealthVideo {...parseRenderInput(input())} />);
    expect(plain).toContain(`src="${PARK}"`);
    const html = renderToStaticMarkup(<HealthVideo {...parseRenderInput(input({[PARK]: {...HD, ...CUT}}))} />);
    expect(html).toContain('src="assets/illustrations/park.cutout.png"');
    expect(html).not.toContain(`src="${PARK}"`);
    const box = (markup: string) => markup.match(/<img[^>]*park[^>]*>/)?.[0].replace(/src="[^"]*"/, '');
    expect(box(html)).toBe(box(plain));
    // Assets outside the variant map are untouched.
    expect(renderToStaticMarkup(<VisualAsset asset={{path: 'assets/board.svg', role: 'whiteboard'}} />))
      .toContain('src="assets/board.svg"');
  });

  it('uses side images inside split PresentationPage without altering layout', () => {
    const page: PresentationPageModel = {
      id: 'page-01',
      layoutKind: 'split',
      startFrame: 0,
      endFrame: 240,
      blockId: null,
      kicker: 'Góc nhìn',
      title: 'Ví dụ tách nền',
      illustrationPath: PARK,
      mascotPath: null,
      mascotPose: null,
      lines: [{id: 'L1', text: 'Một người đứng riêng', revealFrame: 0, endFrame: 240, kind: 'point', sceneId: 'S01'}],
      takeawayFooter: null,
      sceneSlices: [],
      shotIds: ['S01-SH01'],
    };
    const original = renderToStaticMarkup(<PresentationPage page={page} />);
    const withHd = renderToStaticMarkup(
      <IllustrationVariantsContext.Provider value={{[PARK]: HD}}>
        <PresentationPage page={page} />
      </IllustrationVariantsContext.Provider>,
    );
    const withCutout = renderToStaticMarkup(
      <IllustrationVariantsContext.Provider value={{[PARK]: {...HD, ...CUT}}}>
        <PresentationPage page={page} />
      </IllustrationVariantsContext.Provider>,
    );
    expect(original).toContain(`src="${PARK}"`);
    expect(withHd).toContain('src="assets/illustrations/park.hd.png"');
    expect(withCutout).toContain('src="assets/illustrations/park.cutout.png"');
    const normalize = (html: string) => html.replace(/\b(src|href)="[^"]*"/g, '$1="__IMG__"');
    expect(normalize(withHd)).toBe(normalize(original));
    expect(normalize(withCutout)).toBe(normalize(original));
  });
});
