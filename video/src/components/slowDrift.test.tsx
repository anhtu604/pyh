import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {LAYOUTS, LayoutContext} from '../layout';
import {VisualAsset, visualAssetBox} from './VisualAsset';
import {WhiteboardScene} from '../scenes/WhiteboardScene';
import {
  DRIFT_MAX_SCALE,
  LONG_SCENE_SECONDS,
  PRESENTATION_DRIFT_CYCLE_SECONDS,
  PRESENTATION_DRIFT_MAX_SCALE,
  PRESENTATION_DRIFT_MIN_SCALE,
  PRESENTATION_DRIFT_MIN_SECONDS,
  PRESENTATION_DRIFT_PAN_X_PCT,
  PRESENTATION_DRIFT_PAN_Y_PCT,
  presentationDriftTransform,
  slowDriftTransform,
} from './slowDrift';

const clock = vi.hoisted(() => ({frame: 120}));
vi.mock('remotion', async (original) => ({
  ...await original<typeof import('remotion')>(),
  Img: 'img',
  staticFile: (path: string) => path,
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

describe('slowDriftTransform', () => {
  it('is inactive for scenes shorter than 8 seconds', () => {
    for (const duration of [30, 90, 180, LONG_SCENE_SECONDS * 30 - 1]) {
      const state = slowDriftTransform(60, duration, 30);
      expect(state.active).toBe(false);
      expect(state.scale).toBe(1);
      expect(state.transform).toBeUndefined();
    }
  });

  it('activates for scenes >= 8s, stays within 100%..108%, and reverses smoothly every 8s', () => {
    const duration = 900; // 30s
    const start = slowDriftTransform(0, duration, 30);
    const midSeg0 = slowDriftTransform(120, duration, 30);
    const endSeg0 = slowDriftTransform(239, duration, 30);
    const startSeg1 = slowDriftTransform(240, duration, 30);
    const midSeg1 = slowDriftTransform(360, duration, 30);
    const startSeg2 = slowDriftTransform(480, duration, 30);

    expect(start.active).toBe(true);
    expect(start.scale).toBeCloseTo(1, 5);
    expect(midSeg0.scale).toBeGreaterThan(1.03);
    expect(midSeg0.scale).toBeLessThan(DRIFT_MAX_SCALE);
    expect(endSeg0.scale).toBeCloseTo(DRIFT_MAX_SCALE, 3);
    // Continuous across 8s boundary (no sudden jump)
    expect(Math.abs(startSeg1.scale - endSeg0.scale)).toBeLessThan(0.002);
    // Segment 1 reverses direction (zooming back out toward 1.0)
    expect(midSeg1.scale).toBeLessThan(startSeg1.scale);
    expect(startSeg2.scale).toBeCloseTo(1, 5);

    for (let f = 0; f <= duration; f += 15) {
      const s = slowDriftTransform(f, duration, 30);
      expect(s.scale).toBeGreaterThanOrEqual(1);
      expect(s.scale).toBeLessThanOrEqual(DRIFT_MAX_SCALE + 1e-6);
      expect(s.transform).toContain('scale(');
    }
  });
});

describe('presentationDriftTransform (3D.54 split illustration drift)', () => {
  it('stays inactive below 6s and smoothly drifts within <= 12% zoom with zero dead stops on 8s-26s pages', () => {
    expect(presentationDriftTransform(30, PRESENTATION_DRIFT_MIN_SECONDS * 30 - 1, 30).active).toBe(false);

    // Overscan at min scale must cover max horizontal pan so edges never pull away inside overflow:hidden
    expect((PRESENTATION_DRIFT_MIN_SCALE - 1) * 50).toBeGreaterThanOrEqual(PRESENTATION_DRIFT_PAN_X_PCT);
    expect(PRESENTATION_DRIFT_MAX_SCALE).toBeLessThanOrEqual(1.12);

    const duration = 780; // 26s at 30fps
    let prev = presentationDriftTransform(0, duration, 30);
    expect(prev.active).toBe(true);

    for (let f = 15; f <= duration; f += 15) {
      const cur = presentationDriftTransform(f, duration, 30);
      expect(cur.active).toBe(true);
      expect(cur.scale).toBeGreaterThanOrEqual(PRESENTATION_DRIFT_MIN_SCALE - 1e-6);
      expect(cur.scale).toBeLessThanOrEqual(PRESENTATION_DRIFT_MAX_SCALE + 1e-6);
      expect(Math.abs(cur.translateX)).toBeLessThanOrEqual(PRESENTATION_DRIFT_PAN_X_PCT + 1e-6);
      expect(Math.abs(cur.translateY)).toBeLessThanOrEqual(PRESENTATION_DRIFT_PAN_Y_PCT + 1e-6);
      // Quadrature motion never stalls across any 0.5s sample interval
      const motionStep =
        Math.abs(cur.translateX - prev.translateX) +
        Math.abs(cur.translateY - prev.translateY) +
        Math.abs(cur.scale - prev.scale) * 100;
      expect(motionStep).toBeGreaterThan(0.5);
      // Smooth (no sudden jump between 0.5s samples)
      expect(motionStep).toBeLessThan(2.5);
      prev = cur;
    }

    // Periodic continuity across full cycle boundary
    const c0 = presentationDriftTransform(0, duration, 30);
    const c1 = presentationDriftTransform(PRESENTATION_DRIFT_CYCLE_SECONDS * 30, duration, 30);
    expect(c1.scale).toBeCloseTo(c0.scale, 4);
    expect(c1.translateX).toBeCloseTo(c0.translateX, 4);
    expect(c1.translateY).toBeCloseTo(c0.translateY, 4);
  });
});

describe('slow drift integration in VisualAsset and WhiteboardScene', () => {
  it('clips long whiteboard illustrations inside their safe box and leaves short ones static', () => {
    const asset = {path: 'assets/scene01.png', role: 'whiteboard' as const};
    const box = visualAssetBox(asset, false, LAYOUTS.youtube_long);

    clock.frame = 120;
    const shortHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <VisualAsset asset={asset} durationFrames={180} />
      </LayoutContext.Provider>,
    );
    expect(shortHtml).not.toContain('data-slow-drift');
    expect(shortHtml).not.toContain('scale(');

    const longHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <VisualAsset asset={asset} durationFrames={600} />
      </LayoutContext.Provider>,
    );
    expect(longHtml).toContain('data-slow-drift="true"');
    expect(longHtml).toContain('overflow:hidden');
    expect(longHtml).toContain(`width:${box.width}px`);
    expect(longHtml).toContain(`height:${box.height}px`);
    expect(longHtml).toContain('scale(');
  });

  it('applies slow drift to long text-only WhiteboardScene without moving on_screen_text', () => {
    const baseScene = {
      id: 'S08',
      start_frame: 0,
      duration_frames: 600,
      narration: 'Giải thích cơ chế dài.',
      on_screen_text: 'Ý chính cố định',
      visual: 'whiteboard' as const,
      visual_assets: [],
    };
    clock.frame = 120;
    const longHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <WhiteboardScene scene={baseScene} />
      </LayoutContext.Provider>,
    );
    expect(longHtml).toContain('data-slow-drift="true"');
    expect(longHtml).toContain(`top:${LAYOUTS.youtube_long.whiteboardText.top}px`);

    const shortHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <WhiteboardScene scene={{...baseScene, duration_frames: 120}} />
      </LayoutContext.Provider>,
    );
    expect(shortHtml).not.toContain('data-slow-drift="true"');
  });
});
