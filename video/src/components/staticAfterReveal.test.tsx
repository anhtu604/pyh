import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {LAYOUTS, LayoutContext} from '../layout';
import {VisualAsset} from './VisualAsset';
import {PresenterMascot} from './PresenterMascot';
import {WhiteboardScene} from '../scenes/WhiteboardScene';
import {StoryShot} from './r5/StoryShot';
import {CreditCard} from './r5/CreditCard';
import {KeyPointCard} from './r5/KeyPointCard';
import {computeScaleChainAnatomyState, type R5RevisionAsset} from './r5/ScaleChain';
import type {ResolvedR5Shot} from '../types';

// FX2 (bác sĩ 2026-12-12, 1a): each element appears when narrated, then stays still.
// After its reveal, two frames 2 s (60 frames) apart must render identical markup.

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', async (original) => ({
  ...await original<typeof import('remotion')>(),
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => path,
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080}),
}));

const renderAt = (frame: number, el: React.ReactElement): string => {
  clock.frame = frame;
  return renderToStaticMarkup(
    <LayoutContext.Provider value={LAYOUTS.youtube_long}>{el}</LayoutContext.Provider>,
  );
};

describe('FX2 1a: still after reveal', () => {
  it('long whiteboard illustration fades in and then never drifts or zooms', () => {
    const asset = {path: 'assets/scene01.png', role: 'whiteboard' as const};
    const el = <VisualAsset asset={asset} durationFrames={900} />;
    const a = renderAt(120, el);
    const b = renderAt(180, el);
    expect(b).toBe(a);
    expect(a).not.toContain('data-slow-drift');
    expect(a).not.toContain('scale(');
    // The entry fade is kept.
    expect(renderAt(2, el)).not.toBe(a);
  });

  it('long text-only WhiteboardScene stays still once every piece has been written', () => {
    const scene = {
      id: 'S08',
      start_frame: 0,
      duration_frames: 900,
      narration: 'Giải thích cơ chế dài.',
      on_screen_text: 'Ý chính cố định',
      visual: 'whiteboard' as const,
      visual_assets: [],
    };
    const el = <WhiteboardScene scene={scene} />;
    const a = renderAt(600, el);
    const b = renderAt(660, el);
    expect(b).toBe(a);
    expect(a).not.toContain('data-slow-drift');
    // The ink reveal at the start is kept.
    expect(renderAt(5, el)).not.toBe(a);
  });

  it('StoryShot asset fades in and then stays still for the rest of the shot', () => {
    const shot = {
      id: 'SH-STILL',
      kind: 'story',
      tier: null,
      component: 'StoryShot',
      asset_paths: ['assets/medanim/sample-organ.svg'],
      question_ids: [],
      long_shot_reason: null,
      start_frame: 0,
      end_frame: 600,
      actions: [],
      text_windows: [],
    } as unknown as ResolvedR5Shot;
    const assets: R5RevisionAsset[] = [{
      id: 'sample-organ',
      path: 'assets/medanim/sample-organ.svg',
      name: 'Mô hình cơ quan mẫu',
      author: 'Tác giả A',
      repository: 'Kho A',
      license: 'Public Domain',
    }];
    const el = (frame: number) => (
      <StoryShot shot={shot} layout={LAYOUTS.youtube_long} assets={assets} frame={frame} />
    );
    const a = renderAt(0, el(120));
    const b = renderAt(0, el(180));
    expect(b).toBe(a);
    expect(a).not.toMatch(/scale\(1\.0[1-9]/);
  });

  it('PresenterMascot enters and then stays completely still 2 s apart (no breathing bob)', () => {
    const asset = {path: 'assets/brand/mascot/explain.png', role: 'mascot' as const, pose: 'explain' as const};
    const box = {left: 0, top: 669, width: 470, height: 410};
    const el = (
      <PresenterMascot
        asset={asset}
        box={box}
        transition={{enterMode: 'scene_cut', exitMode: 'none', durationFrames: 400}}
      />
    );
    const a = renderAt(60, el);
    const b = renderAt(120, el);
    expect(b).toBe(a);
    // Entrance at frame 2 still differs from settled frame.
    expect(renderAt(2, el)).not.toBe(a);
  });

  it('KeyPointCard and CreditCard stay identical 2 s apart once revealed', () => {
    const shot = {
      id: 'SH-CARD',
      kind: 'recap',
      tier: null,
      component: 'KeyPointCard',
      asset_paths: [],
      question_ids: ['Q1'],
      long_shot_reason: null,
      start_frame: 0,
      end_frame: 400,
      actions: [],
      text_windows: [],
    } as unknown as ResolvedR5Shot;
    const kpItems = [{
      id: 'kp-1',
      indexLabel: '1',
      text: 'Đánh giá sớm trong 72 giờ vàng',
      startFrame: 0,
      endFrame: 400,
      claimIds: ['C01'],
      accentColor: '#18A6A6',
    }];
    const kpA = renderAt(0, <KeyPointCard shot={shot} layout={LAYOUTS.youtube_long} kicker="TÓM TẮT" items={kpItems} frame={60} />);
    const kpB = renderAt(0, <KeyPointCard shot={shot} layout={LAYOUTS.youtube_long} kicker="TÓM TẮT" items={kpItems} frame={120} />);
    expect(kpB).toBe(kpA);

    const assets: R5RevisionAsset[] = [{
      id: 'servier-skin',
      path: 'assets/r5/servier-skin.png',
      name: 'Mặt cắt da',
      author: 'Servier Medical Art',
      repository: 'SMART Servier',
      license: 'CC BY 4.0',
    }];
    const ccA = renderAt(0, <CreditCard shot={shot} layout={LAYOUTS.youtube_long} assets={assets} frame={190} />);
    const ccB = renderAt(0, <CreditCard shot={shot} layout={LAYOUTS.youtube_long} assets={assets} frame={250} />);
    expect(ccB).toBe(ccA);
  });

  it('ScaleChain holds its camera still during an action instead of slow-zooming across shotProgress', () => {
    const shot = {
      id: 'SH-SC',
      kind: 'mechanism',
      tier: 'cơ quan',
      component: 'ScaleChain',
      asset_paths: [],
      question_ids: ['Q1'],
      long_shot_reason: null,
      start_frame: 0,
      end_frame: 400,
      actions: [{
        actor: 'virus',
        compartment: 'cell',
        change: 'target',
        outcome: 'dock',
        start_frame: 0,
        end_frame: 60,
      }],
      text_windows: [],
    } as unknown as ResolvedR5Shot;
    const anatomy = {subject: 'cd4_helper_cell' as const, state: 'diseased' as const, severity: 0.8, motion: 'progressive'};
    const sA = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomy, 120);
    const sB = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomy, 180);
    expect(sB.camera).toEqual(sA.camera);
    expect(sB.camera).toEqual({scale: 1, tx: 0, ty: 0});
    expect(sB.cueProgress).toEqual(sA.cueProgress);
  });
});
