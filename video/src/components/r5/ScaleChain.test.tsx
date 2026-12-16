import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {LABELS as CHARCOAL_LABELS} from '../../anatomy/ActivatedCharcoalAdsorption';
import {LABELS as HIV_LABELS} from '../../anatomy/HivReplicationSteps';
import {LABELS as PEP_LABELS} from '../../anatomy/PepBlockSteps';
import pbn01Fixture from '../../__fixtures__/fx25/pbn01-s21-s24.json';
import hivFixture from '../../__fixtures__/fx25/hiv-s36-s39-s45.json';
import {LAYOUTS, LayoutContext} from '../../layout';
import {AnatomySchema, ResolvedR5ShotSchema, type Anatomy, type ResolvedR5Shot, type SceneBeat} from '../../types';
import {
  ScaleChain,
  computeScaleChainAnatomyState,
  matchStoryboardTextToLabelIds,
} from './ScaleChain';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 0,
  useVideoConfig: () => ({fps: 30, width: 1080, height: 1920, durationInFrames: 300}),
}));

type FixtureScene = {
  id: string;
  start_frame: number;
  duration_frames: number;
  anatomy: unknown;
  beats?: readonly SceneBeat[] | null;
  resolved_shots: readonly unknown[];
};

const getFixtureScene = (scenes: readonly FixtureScene[], id: string): FixtureScene => {
  const scene = scenes.find((s) => s.id === id);
  if (!scene) {
    throw new Error(`Missing fixture scene ${id}`);
  }
  return scene;
};

const parseShots = (scene: FixtureScene): ResolvedR5Shot[] =>
  scene.resolved_shots.map((raw) => ResolvedR5ShotSchema.parse(raw));

const parseAnatomy = (scene: FixtureScene): Anatomy => AnatomySchema.parse(scene.anatomy);

const shotAtLocalFrame = (shots: readonly ResolvedR5Shot[], localFrame: number): ResolvedR5Shot => {
  const match = shots.find((s) => localFrame >= s.start_frame && localFrame < s.end_frame);
  if (!match) {
    throw new Error(`No shot covers local frame ${localFrame}`);
  }
  return match;
};

const extractRenderedLabels = (html: string): string[] =>
  [...html.matchAll(/data-label="([^"]+)"/g)].map((m) => m[1]);

const renderScaleChainAtGlobalFrame = (
  scene: FixtureScene,
  globalFrame: number,
  options?: {useBeats?: boolean},
) => {
  const localFrame = globalFrame - scene.start_frame;
  const shots = parseShots(scene);
  const shot = shotAtLocalFrame(shots, localFrame);
  const anatomy = parseAnatomy(scene);
  const tiers = shot.tier ? [{id: shot.tier, label: shot.tier}] : [];
  const beats = options?.useBeats ? (scene.beats ?? null) : null;
  const state = computeScaleChainAnatomyState(
    shot,
    LAYOUTS.vertical_full,
    anatomy,
    localFrame,
    null,
    beats,
  );
  const html = renderToStaticMarkup(
    <LayoutContext.Provider value={LAYOUTS.vertical_full}>
      <ScaleChain
        shot={shot}
        layout={LAYOUTS.vertical_full}
        tiers={tiers}
        anatomy={anatomy}
        beats={beats}
        frame={localFrame}
      />
    </LayoutContext.Provider>,
  );
  return {localFrame, shot, state, html, renderedLabels: extractRenderedLabels(html)};
};

const assertEveryRenderedLabelHasTarget = (html: string, context: string): void => {
  for (const labelId of extractRenderedLabels(html)) {
    expect(html, `${context}: missing target for rendered label ${labelId}`).toContain(
      `data-label-target="${labelId}"`,
    );
  }
};

describe('ScaleChain storyboard label resolution (FX.25 round 2)', () => {
  it('maps storyboard label texts and raw IDs to valid component LABELS without false positives', () => {
    expect(matchStoryboardTextToLabelIds('charcoal', CHARCOAL_LABELS)).toEqual(['charcoal']);
    expect(matchStoryboardTextToLabelIds('Lỗ xốp', CHARCOAL_LABELS)).toEqual(['pores']);
    expect(matchStoryboardTextToLabelIds('Chất bám', CHARCOAL_LABELS)).toEqual(['adsorption']);
    expect(matchStoryboardTextToLabelIds('Hấp phụ', CHARCOAL_LABELS)).toEqual(['adsorption']);
    expect(matchStoryboardTextToLabelIds('Hấp thu', CHARCOAL_LABELS)).toEqual(['absorption']);
    expect(matchStoryboardTextToLabelIds('Than hoạt tính', CHARCOAL_LABELS)).toEqual(['charcoal']);
    expect(matchStoryboardTextToLabelIds('Chất không bám', CHARCOAL_LABELS)).toEqual(['non_binding']);
    expect(matchStoryboardTextToLabelIds('Tùy từng chất', CHARCOAL_LABELS)).toEqual([]);
    expect(matchStoryboardTextToLabelIds('unknown_id', CHARCOAL_LABELS)).toEqual([]);

    expect(matchStoryboardTextToLabelIds('HIV gắn CD4', HIV_LABELS)).toEqual(['hiv']);
    expect(matchStoryboardTextToLabelIds('Sau 2–4 tuần', HIV_LABELS)).toEqual([]);
    expect(matchStoryboardTextToLabelIds('Thuốc chặn nhân lên', PEP_LABELS)).toEqual([]);
  });

  it('PB-N01 S21-S24 real data: never leaks absorb or out-of-scene labels into S21/S23/S24, keeps absorb in S22 and non_binding in S24', () => {
    const scenes = pbn01Fixture.scenes as unknown as FixtureScene[];
    const s21 = getFixtureScene(scenes, 'S21');
    const s22 = getFixtureScene(scenes, 'S22');
    const s23 = getFixtureScene(scenes, 'S23');
    const s24 = getFixtureScene(scenes, 'S24');

    // S21: frame 3124 (SH_S21_02, label "Chất bám") + SH_S21_01 (label "Lỗ xốp") + end of both shots.
    for (const globalFrame of [s21.start_frame + 40, s21.start_frame + 79, 3124, s21.start_frame + s21.duration_frames - 1]) {
      const res = renderScaleChainAtGlobalFrame(s21, globalFrame);
      expect(res.html, `S21@${globalFrame} must not draw absorb cue`).not.toContain('data-cue="absorb"');
      expect(res.html, `S21@${globalFrame} must not draw pass cue`).not.toContain('data-cue="pass"');
      expect(res.renderedLabels, `S21@${globalFrame} labels`).not.toContain('absorption');
      expect(res.renderedLabels, `S21@${globalFrame} labels`).not.toContain('capillary');
      expect(res.renderedLabels, `S21@${globalFrame} labels`).not.toContain('non_binding');
      assertEveryRenderedLabelHasTarget(res.html, `S21@${globalFrame}`);
    }
    const s21Frame3124 = renderScaleChainAtGlobalFrame(s21, 3124);
    expect(s21Frame3124.state.visibleLabels).toEqual(['adsorption']);
    expect(s21Frame3124.renderedLabels).toEqual(['adsorption']);

    // S22: frame 3228 (SH_S22_01, label "Hấp thu") HAS absorb; neither shot leaks non_binding.
    const s22Frame3228 = renderScaleChainAtGlobalFrame(s22, 3228);
    expect(s22Frame3228.state.visibleLabels).toEqual(['absorption']);
    expect(s22Frame3228.html).toContain('data-cue="absorb"');
    expect(s22Frame3228.renderedLabels).toContain('absorption');
    expect(s22Frame3228.html).not.toContain('data-cue="pass"');
    expect(s22Frame3228.renderedLabels).not.toContain('non_binding');
    assertEveryRenderedLabelHasTarget(s22Frame3228.html, 'S22@3228');

    const s22SecondShot = renderScaleChainAtGlobalFrame(s22, s22.start_frame + 120);
    expect(s22SecondShot.html).toContain('data-cue="absorb"');
    expect(s22SecondShot.renderedLabels).toEqual(['adsorption']);
    expect(s22SecondShot.html).not.toContain('data-cue="pass"');
    expect(s22SecondShot.renderedLabels).not.toContain('non_binding');
    assertEveryRenderedLabelHasTarget(s22SecondShot.html, 'S22@SH02');

    // S23: frame 3459 (SH_S23_02, label "Tùy từng chất") + SH_S23_01 + end of both shots.
    for (const globalFrame of [s23.start_frame + 30, s23.start_frame + 66, 3459, s23.start_frame + s23.duration_frames - 1]) {
      const res = renderScaleChainAtGlobalFrame(s23, globalFrame);
      expect(res.html, `S23@${globalFrame} must not draw absorb cue`).not.toContain('data-cue="absorb"');
      expect(res.html, `S23@${globalFrame} must not draw pass cue`).not.toContain('data-cue="pass"');
      expect(res.renderedLabels, `S23@${globalFrame} labels`).not.toContain('absorption');
      expect(res.renderedLabels, `S23@${globalFrame} labels`).not.toContain('capillary');
      expect(res.renderedLabels, `S23@${globalFrame} labels`).not.toContain('non_binding');
      assertEveryRenderedLabelHasTarget(res.html, `S23@${globalFrame}`);
    }
    const s23Frame3459 = renderScaleChainAtGlobalFrame(s23, 3459);
    expect(s23Frame3459.html).toContain('data-cue="affinity"');
    expect(s23Frame3459.renderedLabels).toEqual(['charcoal']);

    // S24: frame 3658 (SH_S24_02, label "Chất không bám") HAS non_binding + pass, NO absorb/absorption/capillary.
    for (const globalFrame of [s24.start_frame + 50, s24.start_frame + 105, 3658, s24.start_frame + s24.duration_frames - 1]) {
      const res = renderScaleChainAtGlobalFrame(s24, globalFrame);
      expect(res.html, `S24@${globalFrame} must not draw absorb cue`).not.toContain('data-cue="absorb"');
      expect(res.renderedLabels, `S24@${globalFrame} labels`).not.toContain('absorption');
      expect(res.renderedLabels, `S24@${globalFrame} labels`).not.toContain('capillary');
      assertEveryRenderedLabelHasTarget(res.html, `S24@${globalFrame}`);
    }
    const s24Frame3658 = renderScaleChainAtGlobalFrame(s24, 3658);
    expect(s24Frame3658.state.visibleLabels).toEqual(['non_binding']);
    expect(s24Frame3658.html).toContain('data-cue="pass"');
    expect(s24Frame3658.renderedLabels).toEqual(['non_binding']);

    // Optional beats prop keeps only valid beat label IDs declared in LABELS.
    const s21WithBeats = renderScaleChainAtGlobalFrame(s21, 3124, {useBeats: true});
    expect(s21WithBeats.renderedLabels).toEqual(['charcoal', 'pores', 'adsorption']);
    expect(s21WithBeats.html).not.toContain('data-cue="absorb"');
    expect(s21WithBeats.html).not.toContain('data-cue="pass"');
  });

  it('HIV S36/S39/S45 real data: scopes labels to storyboard windows and active cues without leaking later steps', () => {
    const scenes = hivFixture.scenes as unknown as FixtureScene[];
    const s36 = getFixtureScene(scenes, 'S36');
    const s39 = getFixtureScene(scenes, 'S39');
    const s45 = getFixtureScene(scenes, 'S45');

    // S36 frame 5355: storyboard label "HIV gắn CD4" + action "bind" -> only "hiv", no viral_rna/viral_dna/new_virus leak.
    const s36Res = renderScaleChainAtGlobalFrame(s36, 5355);
    expect(s36Res.state.visibleLabels).toEqual(['hiv']);
    expect(s36Res.renderedLabels).toEqual(['hiv']);
    expect(s36Res.html).toContain('data-step="bind"');
    expect(s36Res.html).not.toContain('data-step="enter"');
    expect(s36Res.html).not.toContain('data-step="reverse_transcribe"');
    expect(s36Res.html).not.toContain('data-step="bud"');
    assertEveryRenderedLabelHasTarget(s36Res.html, 'HIV S36@5355');

    // S39 frame 5783: unmatched label "Thuốc chặn nhân lên" + action "block_rt" -> only block_rt + host_dna, no block_integrate leak.
    const s39Res = renderScaleChainAtGlobalFrame(s39, 5783);
    expect(s39Res.renderedLabels).toContain('block_rt');
    expect(s39Res.renderedLabels).not.toContain('block_integrate');
    expect(s39Res.renderedLabels).not.toContain('hiv');
    expect(s39Res.html).toContain('data-block="rt"');
    expect(s39Res.html).not.toContain('data-block="integrate"');
    assertEveryRenderedLabelHasTarget(s39Res.html, 'HIV S39@5783');

    // S45 frame 6934 (S45_SH02): no storyboard labels, action "reverse_transcribe" -> fallback scoped to active cues, no bud/new_virus leak.
    const s45Mid = renderScaleChainAtGlobalFrame(s45, 6934);
    expect(s45Mid.renderedLabels).toContain('viral_dna');
    expect(s45Mid.renderedLabels).not.toContain('new_virus');
    expect(s45Mid.html).toContain('data-step="reverse_transcribe"');
    expect(s45Mid.html).not.toContain('data-step="bud"');
    assertEveryRenderedLabelHasTarget(s45Mid.html, 'HIV S45@6934');

    // S45_SH03 (bud action): new_virus appears only once the budding shot is active.
    const s45Late = renderScaleChainAtGlobalFrame(s45, s45.start_frame + 210);
    expect(s45Late.renderedLabels).toContain('new_virus');
    expect(s45Late.html).toContain('data-step="bud"');
    assertEveryRenderedLabelHasTarget(s45Late.html, 'HIV S45@SH03');
  });
});
