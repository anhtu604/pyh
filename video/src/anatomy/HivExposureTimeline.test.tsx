import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import fx35Fixture from '../__fixtures__/fx35/hiv-s45-s48.json';
import {ScaleChain} from '../components/r5/ScaleChain';
import {LAYOUTS, LayoutContext} from '../layout';
import {
  AnatomySchema,
  ResolvedR5ShotSchema,
  phraseInNarration,
  type Anatomy,
  type ResolvedR5Shot,
} from '../types';
import {pointInTargetBox} from './annotations';
import {
  AXIS_X0,
  AXIS_X1,
  AXIS_Y,
  BAND_HEIGHT,
  BAND_TOP,
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  HivExposureTimeline,
  INNER_FRAME,
  LABELS,
  PEP_X1,
  REVEAL_WINDOW_RATIO,
  STAGE_FRAME,
  SYMPTOM_X0,
  SYMPTOM_X1,
  revealEase,
} from './HivExposureTimeline';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 300}),
}));

const LAYERS = [
  'stage-frame',
  'timeline-axis',
  'pep-window-band',
  'symptom-window-band',
  'viral-rise-curve',
  'feeling-flat-curve',
] as const;

const ZERO_CUES: Record<(typeof CUE_ACTIONS)[number], number> = {
  axis: 0,
  pep_window: 0,
  symptom_band: 0,
  viral_rise: 0,
  feeling_flat: 0,
  symptom_focus: 0,
  no_symptom: 0,
};

const extractAttrOpacity = (svg: string, markerAttr: string): number | null => {
  const escaped = markerAttr.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const tagMatch = svg.match(new RegExp(`<g[^>]*${escaped}[^>]*>`));
  if (!tagMatch) return null;
  const opMatch = tagMatch[0].match(/\bopacity="([^"]+)"/);
  return opMatch ? Number(opMatch[1]) : 1;
};

const extractLayer = (svg: string, layer: string): string => {
  const match = svg.match(
    new RegExp(
      `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)(?=<g[^>]*data-layer=|</svg>)`,
    ),
  );
  return match ? match[0] : '';
};

const extractRectBox = (
  svg: string,
  markerAttr: string,
): {x: number; y: number; width: number; height: number} | null => {
  const escaped = markerAttr.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = svg.match(new RegExp(`<rect[^>]*${escaped}[^>]*>`));
  if (!match) return null;
  const num = (attr: string) => Number(match[0].match(new RegExp(`\\b${attr}="([^"]+)"`))?.[1]);
  return {x: num('x'), y: num('y'), width: num('width'), height: num('height')};
};

const extractRenderedLabels = (html: string): string[] =>
  [...html.matchAll(/data-label="([^"]+)"/g)].map((m) => m[1]);

const extractRenderedLabelBoxes = (
  svg: string,
): Array<{id: string; x: number; y: number; width: number; height: number}> => {
  const boxes: Array<{id: string; x: number; y: number; width: number; height: number}> = [];
  const labelRe = /<g[^>]*data-label="([^"]+)"[^>]*>[\s\S]*?<rect[^>]*x="([^"]+)"[^>]*y="([^"]+)"[^>]*width="([^"]+)"[^>]*height="([^"]+)"[^>]*>/g;
  let match: RegExpExecArray | null;
  while ((match = labelRe.exec(svg)) !== null) {
    boxes.push({
      id: match[1],
      x: Number(match[2]),
      y: Number(match[3]),
      width: Number(match[4]),
      height: Number(match[5]),
    });
  }
  return boxes;
};

type FixtureWord = {text: string; start_frame: number; end_frame: number};
type FixtureScene = {
  id: string;
  start_frame: number;
  duration_frames: number;
  narration: string;
  anatomy: Record<string, unknown>;
  resolved_shots: readonly unknown[];
  words: readonly FixtureWord[];
};

const normalizeToken = (raw: string): string =>
  raw.normalize('NFC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');

const findPhraseStartFrame = (scene: FixtureScene, phrase: string): number => {
  expect(phraseInNarration(phrase, scene.narration), `${scene.id} missing phrase "${phrase}"`).toBe(
    true,
  );
  const needle = phrase.split(/\s+/).map(normalizeToken).filter(Boolean);
  const words = scene.words.map((w) => ({...w, norm: normalizeToken(w.text)}));
  for (let i = 0; i <= words.length - needle.length; i++) {
    if (needle.every((tok, j) => words[i + j].norm === tok)) {
      return words[i].start_frame;
    }
  }
  throw new Error(`Phrase "${phrase}" not aligned in ${scene.id} words`);
};

const shotAtLocalFrame = (shots: readonly ResolvedR5Shot[], localFrame: number): ResolvedR5Shot => {
  const match = shots.find((s) => localFrame >= s.start_frame && localFrame < s.end_frame);
  if (!match) {
    throw new Error(`No shot covers local frame ${localFrame}`);
  }
  return match;
};

const renderFixtureSceneWithTimeline = (
  scene: FixtureScene,
  cues: ReadonlyArray<{word: string; action: (typeof CUE_ACTIONS)[number]}>,
  localFrame: number,
) => {
  const resolvedCues = cues.map((c) => ({
    word: c.word,
    action: c.action,
    start_frame: findPhraseStartFrame(scene, c.word),
  }));
  const anatomy: Anatomy = AnatomySchema.parse({
    ...scene.anatomy,
    subject: 'hiv_exposure_timeline',
    cues: resolvedCues,
  });
  const shots = scene.resolved_shots.map((raw) => ResolvedR5ShotSchema.parse(raw));
  const shot = shotAtLocalFrame(shots, localFrame);
  const tiers = shot.tier ? [{id: shot.tier, label: shot.tier}] : [];

  clock.frame = localFrame;
  const html = renderToStaticMarkup(
    <LayoutContext.Provider value={LAYOUTS.youtube_long}>
      <ScaleChain
        shot={shot}
        layout={LAYOUTS.youtube_long}
        tiers={tiers}
        anatomy={anatomy}
        frame={localFrame}
      />
    </LayoutContext.Provider>,
  );

  const renderedLabels = extractRenderedLabels(html);
  for (const labelId of renderedLabels) {
    expect(html, `${scene.id}@${localFrame}: missing target for ${labelId}`).toContain(
      `data-label-target="${labelId}"`,
    );
  }
  return {html, renderedLabels, resolvedCues};
};

describe('HivExposureTimeline', () => {
  it('satisfies geometry, on-axis bands, qualitative curves without dots, tick labels, and no extra numbers', () => {
    const svg = renderToStaticMarkup(<HivExposureTimeline state="diseased" severity={0.5} />);

    expect(svg).toContain('viewBox="0 0 560 560"');
    expect(svg).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=|NaN/i);
    // No alarm red hexes anywhere in rendered output.
    expect(svg.toUpperCase()).not.toMatch(/#(ED4659|C84B52|D8574B|FF0000|E53935)/);

    // CONTENT_BOX inside square 560x560 viewBox with >= 75% coverage.
    expect(CONTENT_BOX.left).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.top).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.left + CONTENT_BOX.width).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.top + CONTENT_BOX.height).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.width / 560).toBeGreaterThanOrEqual(0.75);
    expect(CONTENT_BOX.height / 560).toBeGreaterThanOrEqual(0.75);

    // Non-linear scale: 0 -> 72h occupies ~35% of axis width, with a clear visible gap before 2–4w band.
    const pepRatio = (PEP_X1 - AXIS_X0) / (AXIS_X1 - AXIS_X0);
    expect(pepRatio).toBeGreaterThanOrEqual(0.3);
    expect(pepRatio).toBeLessThanOrEqual(0.4);
    expect(SYMPTOM_X0 - PEP_X1).toBeGreaterThanOrEqual(80);
    expect(svg).toContain('data-scale-break="nonlinear"');

    // (b) Both teal (0–72h) and yellow (2–4w) bands sit directly ON the timeline axis
    // with exact x-coordinates matching the 0–72h and 2–4w axis segments.
    const pepRect = extractRectBox(svg, 'data-band-rect="pep_window"');
    const symptomRect = extractRectBox(svg, 'data-band-rect="symptom"');
    expect(pepRect).toEqual({
      x: AXIS_X0,
      y: BAND_TOP,
      width: PEP_X1 - AXIS_X0,
      height: BAND_HEIGHT,
    });
    expect(symptomRect).toEqual({
      x: SYMPTOM_X0,
      y: BAND_TOP,
      width: SYMPTOM_X1 - SYMPTOM_X0,
      height: BAND_HEIGHT,
    });
    expect(pepRect!.y).toBeLessThan(AXIS_Y);
    expect(pepRect!.y + pepRect!.height).toBeGreaterThan(AXIS_Y);
    expect(symptomRect!.y).toBeLessThan(AXIS_Y);
    expect(symptomRect!.y + symptomRect!.height).toBeGreaterThan(AXIS_Y);

    // (c) Qualitative viral and feeling curves must have ZERO <circle> data-point markers.
    const viralLayer = extractLayer(svg, 'viral-rise-curve');
    const feelingLayer = extractLayer(svg, 'feeling-flat-curve');
    expect(viralLayer).toContain('data-curve="viral_rise"');
    expect(feelingLayer).toContain('data-curve="feeling_flat"');
    expect(viralLayer).not.toContain('<circle');
    expect(feelingLayer).not.toContain('<circle');

    // All declared layers rendered in back-to-front order.
    let lastIndex = -1;
    for (const layer of LAYERS) {
      const idx = svg.indexOf(`data-layer="${layer}"`);
      expect(idx, `missing layer ${layer}`).toBeGreaterThan(lastIndex);
      lastIndex = idx;
    }

    // Focus regions bounded within viewBox.
    for (const region of Object.values(FOCUS_REGIONS)) {
      expect(region.left).toBeGreaterThanOrEqual(0);
      expect(region.top).toBeGreaterThanOrEqual(0);
      expect(region.left + region.width).toBeLessThanOrEqual(560);
      expect(region.top + region.height).toBeLessThanOrEqual(560);
    }

    // Labels: <= 6, strictly inside CONTENT_BOX AND inner dark frame, zero pairwise overlap, anchor inside targetBox.
    const labelEntries = Object.entries(LABELS);
    expect(labelEntries.length).toBeLessThanOrEqual(6);
    expect(labelEntries.length).toBe(6);

    labelEntries.forEach(([id, a], index) => {
      expect(a.region in FOCUS_REGIONS, `${id} region`).toBe(true);
      expect(a.x, `${id} left in CONTENT_BOX`).toBeGreaterThanOrEqual(CONTENT_BOX.left);
      expect(a.y, `${id} top in CONTENT_BOX`).toBeGreaterThanOrEqual(CONTENT_BOX.top);
      expect(a.x + a.width, `${id} right in CONTENT_BOX`).toBeLessThanOrEqual(
        CONTENT_BOX.left + CONTENT_BOX.width,
      );
      expect(a.y + a.height, `${id} bottom in CONTENT_BOX`).toBeLessThanOrEqual(
        CONTENT_BOX.top + CONTENT_BOX.height,
      );
      expect(a.x, `${id} left in inner frame`).toBeGreaterThanOrEqual(INNER_FRAME.left);
      expect(a.y, `${id} top in inner frame`).toBeGreaterThanOrEqual(INNER_FRAME.top);
      expect(a.x + a.width, `${id} right in inner frame`).toBeLessThanOrEqual(
        INNER_FRAME.left + INNER_FRAME.width,
      );
      expect(a.y + a.height, `${id} bottom in inner frame`).toBeLessThanOrEqual(
        INNER_FRAME.top + INNER_FRAME.height,
      );
      expect(a.targetBox).toBeDefined();
      expect(pointInTargetBox(a.anchor, a.targetBox!), `${id} anchor inside targetBox`).toBe(true);
      for (const [otherId, b] of labelEntries.slice(index + 1)) {
        const overlaps =
          a.x < b.x + b.width &&
          a.x + a.width > b.x &&
          a.y < b.y + b.height &&
          a.y + a.height > b.y;
        expect(overlaps, `${id} overlaps ${otherId}`).toBe(false);
      }
    });

    // Missing cue fallback: final state shows full axis, both bands (symptom not dimmed), both curves, and 4 axis ticks.
    expect(svg).toContain('data-cue="axis"');
    expect(svg).toContain('data-band="pep_window"');
    expect(svg).toContain('data-band="symptom"');
    expect(svg).toContain('data-curve="viral_rise"');
    expect(svg).toContain('data-curve="feeling_flat"');
    expect(svg).toContain('data-lane="signal-tracks"');
    expect(svg).toContain('data-axis-tick="0"');
    expect(svg).toContain('data-axis-tick="72h"');
    expect(svg).toContain('data-axis-tick="2w"');
    expect(svg).toContain('data-axis-tick="4w"');
    expect(extractAttrOpacity(svg, 'data-band="symptom"')).toBe(1);
    expect(extractAttrOpacity(svg, 'data-curve="viral_rise"')).toBe(1);

    // Approved labels + 4 axis ticks only; every numeric token in visible text is strictly in {0, 72, 2, 4}.
    const allLabeled = renderToStaticMarkup(
      <HivExposureTimeline state="diseased" severity={1} visibleLabels={Object.keys(LABELS)} />,
    );
    const ariaLabel = allLabeled.match(/aria-label="([^"]*)"/)?.[1] ?? '';
    const visibleText = allLabeled.replace(/<[^>]+>/g, ' ').trim();
    const combined = `${ariaLabel} ${visibleText}`;
    expect(combined).not.toContain('%');
    expect(combined).not.toMatch(/\b(TDF|3TC|FTC|DTG)\b/i);
    const numbersFound = new Set(combined.match(/\d+/g) ?? []);
    expect([...numbersFound].every((n) => ['0', '72', '2', '4'].includes(n))).toBe(true);
  });

  it('(a) keeps every rendered label box strictly inside CONTENT_BOX and stage frame across all cue combinations', () => {
    const combinations: Array<{
      name: string;
      cueProgress?: Record<string, number>;
      visibleLabels?: readonly string[];
    }> = [
      {name: 'default all labels', cueProgress: undefined, visibleLabels: Object.keys(LABELS)},
      {
        name: 'S45 cues',
        cueProgress: {...ZERO_CUES, axis: 1, pep_window: 1, symptom_band: 1},
        visibleLabels: ['exposure_zero', 'pep_window', 'symptom_band'],
      },
      {
        name: 'S46 cues',
        cueProgress: {...ZERO_CUES, axis: 1, viral_rise: 1, feeling_flat: 1},
        visibleLabels: ['viral_rise', 'feeling_flat'],
      },
      {
        name: 'S47 symptom_focus',
        cueProgress: {...ZERO_CUES, axis: 1, symptom_focus: 1},
      },
      {
        name: 'S48 no_symptom + symptom_band',
        cueProgress: {...ZERO_CUES, axis: 1, symptom_band: 1, viral_rise: 1, no_symptom: 1},
        visibleLabels: ['symptom_band', 'no_symptom'],
      },
      {
        name: 'all cues active + all labels',
        cueProgress: Object.fromEntries(CUE_ACTIONS.map((a) => [a, 1])),
        visibleLabels: Object.keys(LABELS),
      },
    ];

    for (const combo of combinations) {
      const svg = renderToStaticMarkup(
        <HivExposureTimeline
          state="diseased"
          severity={0.6}
          cueProgress={combo.cueProgress}
          visibleLabels={combo.visibleLabels}
        />,
      );
      const boxes = extractRenderedLabelBoxes(svg);
      expect(boxes.length, `${combo.name} rendered labels`).toBeGreaterThan(0);
      expect(boxes.length, `${combo.name} <= 6 labels`).toBeLessThanOrEqual(6);

      boxes.forEach((box, idx) => {
        expect(box.x, `${combo.name}/${box.id} left >= CONTENT_BOX.left`).toBeGreaterThanOrEqual(
          CONTENT_BOX.left,
        );
        expect(box.y, `${combo.name}/${box.id} top >= CONTENT_BOX.top`).toBeGreaterThanOrEqual(
          CONTENT_BOX.top,
        );
        expect(
          box.x + box.width,
          `${combo.name}/${box.id} right <= CONTENT_BOX right`,
        ).toBeLessThanOrEqual(CONTENT_BOX.left + CONTENT_BOX.width);
        expect(
          box.y + box.height,
          `${combo.name}/${box.id} bottom <= CONTENT_BOX bottom`,
        ).toBeLessThanOrEqual(CONTENT_BOX.top + CONTENT_BOX.height);

        expect(box.x, `${combo.name}/${box.id} left inside frame`).toBeGreaterThanOrEqual(
          STAGE_FRAME.left,
        );
        expect(box.y, `${combo.name}/${box.id} top inside frame`).toBeGreaterThanOrEqual(
          STAGE_FRAME.top,
        );
        expect(
          box.x + box.width,
          `${combo.name}/${box.id} right inside frame`,
        ).toBeLessThanOrEqual(STAGE_FRAME.left + STAGE_FRAME.width);
        expect(
          box.y + box.height,
          `${combo.name}/${box.id} bottom inside frame`,
        ).toBeLessThanOrEqual(STAGE_FRAME.top + STAGE_FRAME.height);

        for (const other of boxes.slice(idx + 1)) {
          const overlaps =
            box.x < other.x + other.width &&
            box.x + box.width > other.x &&
            box.y < other.y + other.height &&
            box.y + box.height > other.y;
          expect(overlaps, `${combo.name}: ${box.id} overlaps ${other.id}`).toBe(false);
        }
      });
    }
  });

  it('controls each cue independently, gates lower lane & axis ticks, and dims 2–4w band on no_symptom without a dashed circle', () => {
    expect(CUE_ACTIONS).toEqual([
      'axis',
      'pep_window',
      'symptom_band',
      'viral_rise',
      'feeling_flat',
      'symptom_focus',
      'no_symptom',
    ]);

    const empty = renderToStaticMarkup(
      <HivExposureTimeline state="diseased" severity={0.5} cueProgress={ZERO_CUES} />,
    );
    for (const action of CUE_ACTIONS) {
      expect(empty, `all-zero should hide ${action}`).not.toContain(`data-cue="${action}"`);
    }
    expect(empty).not.toContain('data-band=');
    expect(empty).not.toContain('data-curve=');
    expect(empty).not.toContain('data-label=');
    expect(empty).not.toContain('data-lane="signal-tracks"');
    expect(empty).not.toContain('data-axis-tick=');

    // Individual cue toggles (0 -> hidden, 1 -> shown) + matching axis ticks.
    const axisOnly = renderToStaticMarkup(
      <HivExposureTimeline state="diseased" severity={0.5} cueProgress={{...ZERO_CUES, axis: 1}} />,
    );
    expect(axisOnly).toContain('data-cue="axis"');
    expect(axisOnly).toContain('data-axis-tick="0"');
    expect(axisOnly).not.toContain('data-axis-tick="72h"');
    expect(axisOnly).not.toContain('data-axis-tick="2w"');
    expect(axisOnly).not.toContain('data-band=');
    expect(axisOnly).not.toContain('data-curve=');
    expect(axisOnly).not.toContain('data-lane="signal-tracks"');

    const pepOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, pep_window: 1}}
      />,
    );
    expect(pepOnly).toContain('data-cue="pep_window"');
    expect(pepOnly).toContain('data-band="pep_window"');
    expect(pepOnly).toContain('data-axis-tick="72h"');
    expect(pepOnly).not.toContain('data-cue="axis"');
    expect(pepOnly).not.toContain('data-band="symptom"');
    expect(pepOnly).not.toContain('data-lane="signal-tracks"');

    const symptomOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, symptom_band: 1}}
      />,
    );
    expect(symptomOnly).toContain('data-cue="symptom_band"');
    expect(symptomOnly).toContain('data-band="symptom"');
    expect(symptomOnly).toContain('data-axis-tick="2w"');
    expect(symptomOnly).toContain('data-axis-tick="4w"');
    expect(symptomOnly).toContain('stroke-dasharray="8 5"');
    expect(extractAttrOpacity(symptomOnly, 'data-band="symptom"')).toBe(1);
    expect(symptomOnly).not.toContain('data-cue="symptom_focus"');
    expect(symptomOnly).not.toContain('data-band="pep_window"');
    expect(symptomOnly).not.toContain('data-lane="signal-tracks"');

    // (d) S45 cue set (viral_rise = feeling_flat = 0) does NOT draw the empty lower lane.
    const s45CuesOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.4}
        cueProgress={{...ZERO_CUES, axis: 1, pep_window: 1, symptom_band: 1}}
      />,
    );
    expect(s45CuesOnly).not.toContain('data-lane="signal-tracks"');

    const viralOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, viral_rise: 1}}
      />,
    );
    expect(viralOnly).toContain('data-cue="viral_rise"');
    expect(viralOnly).toContain('data-curve="viral_rise"');
    expect(viralOnly).toContain('data-lane="signal-tracks"');
    expect(extractLayer(viralOnly, 'viral-rise-curve')).not.toContain('<circle');
    expect(viralOnly).not.toContain('data-curve="feeling_flat"');

    const feelingOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, feeling_flat: 1}}
      />,
    );
    expect(feelingOnly).toContain('data-cue="feeling_flat"');
    expect(feelingOnly).toContain('data-curve="feeling_flat"');
    expect(feelingOnly).toContain('data-lane="signal-tracks"');
    expect(extractLayer(feelingOnly, 'feeling-flat-curve')).not.toContain('<circle');
    expect(feelingOnly).not.toContain('data-curve="viral_rise"');

    const focusOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, symptom_focus: 1}}
      />,
    );
    expect(focusOnly).toContain('data-cue="symptom_focus"');
    expect(focusOnly).toContain('data-band="symptom"');
    expect(focusOnly).toContain('data-label="symptom_band"');
    expect(focusOnly).toContain('2–4 tuần: có thể có biểu hiện giống cúm');
    expect(focusOnly).not.toContain('data-lane="signal-tracks"');

    // no_symptom = 1 dims 2–4 week band, places label below dimmed band (no dashed circle), keeps viral curve.
    const fullBeforeNoSymptom = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{
          axis: 1,
          pep_window: 1,
          symptom_band: 1,
          viral_rise: 1,
          feeling_flat: 1,
          symptom_focus: 0,
          no_symptom: 0,
        }}
      />,
    );
    const fullWithNoSymptom = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{
          axis: 1,
          pep_window: 1,
          symptom_band: 1,
          viral_rise: 1,
          feeling_flat: 1,
          symptom_focus: 0,
          no_symptom: 1,
        }}
      />,
    );
    const bandBefore = extractAttrOpacity(fullBeforeNoSymptom, 'data-band="symptom"')!;
    const bandAfter = extractAttrOpacity(fullWithNoSymptom, 'data-band="symptom"')!;
    expect(bandBefore).toBe(1);
    expect(bandAfter).toBeGreaterThan(0);
    expect(bandAfter).toBeLessThan(bandBefore);
    expect(bandAfter).toBeLessThanOrEqual(0.35);

    expect(extractAttrOpacity(fullWithNoSymptom, 'data-curve="viral_rise"')).toBe(1);
    expect(fullWithNoSymptom).toContain('data-cue="no_symptom"');
    expect(fullWithNoSymptom).toContain('data-label="no_symptom"');
    expect(fullWithNoSymptom).toContain('Có người không có biểu hiện');
    // Symptom band layer must not draw any stray dashed circle on no_symptom.
    expect(extractLayer(fullWithNoSymptom, 'symptom-window-band')).not.toContain('<circle');
    // no_symptom label sits strictly below the dimmed 2–4w band and far below symptom_band label.
    expect(LABELS.no_symptom.y).toBeGreaterThan(BAND_TOP + BAND_HEIGHT);
    expect(LABELS.no_symptom.y).toBeGreaterThan(LABELS.symptom_band.y + LABELS.symptom_band.height + 60);

    // Even when only no_symptom=1 is passed, the 2–4w band is dimmed and the viral curve remains visible.
    const noSymptomOnly = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, no_symptom: 1}}
      />,
    );
    expect(noSymptomOnly).toContain('Có người không có biểu hiện');
    expect(extractAttrOpacity(noSymptomOnly, 'data-band="symptom"')).toBeLessThanOrEqual(0.35);
    expect(extractAttrOpacity(noSymptomOnly, 'data-curve="viral_rise"')).toBe(1);
  });

  it('follows reveal-then-still (smoothstep) and renders identical SVG across frames after cue settles', () => {
    expect(revealEase(0)).toBe(0);
    expect(revealEase(REVEAL_WINDOW_RATIO / 2)).toBeGreaterThan(0);
    expect(revealEase(REVEAL_WINDOW_RATIO / 2)).toBeLessThan(1);
    expect(revealEase(REVEAL_WINDOW_RATIO)).toBe(1);
    expect(revealEase(1)).toBe(1);

    const midReveal = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, axis: 0.2, pep_window: 0.2, viral_rise: 0.2}}
      />,
    );
    const settledAt04 = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, axis: 0.4, pep_window: 0.4, viral_rise: 0.4}}
      />,
    );
    const settledAt10 = renderToStaticMarkup(
      <HivExposureTimeline
        state="diseased"
        severity={0.5}
        cueProgress={{...ZERO_CUES, axis: 1, pep_window: 1, viral_rise: 1}}
      />,
    );
    expect(midReveal).not.toBe(settledAt10);
    expect(settledAt04).toBe(settledAt10);

    // Two distinct frames 2 seconds apart after reveal produce bit-for-bit identical SVG.
    const allDone = {
      axis: 1,
      pep_window: 1,
      symptom_band: 1,
      viral_rise: 1,
      feeling_flat: 1,
      symptom_focus: 0,
      no_symptom: 0,
    };
    clock.frame = 300;
    const frameA = renderToStaticMarkup(
      <HivExposureTimeline state="diseased" severity={0.5} cueProgress={allDone} />,
    );
    clock.frame = 360;
    const frameB = renderToStaticMarkup(
      <HivExposureTimeline state="diseased" severity={0.5} cueProgress={allDone} />,
    );
    expect(frameB).toBe(frameA);
  });

  it('renders real PYH-006 fixture S45–S48 via ScaleChain with exact labels and no empty lower lane in S45', () => {
    const scenes = fx35Fixture.scenes as unknown as FixtureScene[];
    const byId = (id: string) => {
      const found = scenes.find((s) => s.id === id);
      if (!found) throw new Error(`Missing scene ${id} in fx35 fixture`);
      return found;
    };

    // S45: "bảy mươi hai giờ" (pep_window) / "muộn hơn" (symptom_band) (+ "mốc" axis).
    // (d) viral_rise = feeling_flat = 0 -> must NOT draw the empty lower signal lane.
    const s45 = byId('S45');
    const s45End = renderFixtureSceneWithTimeline(
      s45,
      [
        {word: 'mốc', action: 'axis'},
        {word: 'bảy mươi hai giờ', action: 'pep_window'},
        {word: 'muộn hơn', action: 'symptom_band'},
      ],
      s45.duration_frames - 1,
    );
    expect(s45End.renderedLabels).toEqual(['exposure_zero', 'pep_window', 'symptom_band']);
    expect(s45End.html).toContain('Lúc tiếp xúc');
    expect(s45End.html).toContain('Trong 72 giờ: có thể bắt đầu PEP');
    expect(s45End.html).toContain('2–4 tuần: có thể có biểu hiện giống cúm');
    expect(s45End.html).toContain('data-axis-tick="0"');
    expect(s45End.html).toContain('data-axis-tick="72h"');
    expect(s45End.html).toContain('data-axis-tick="2w"');
    expect(s45End.html).toContain('data-axis-tick="4w"');
    expect(s45End.html).not.toContain('data-lane="signal-tracks"');
    expect(s45End.html).not.toContain('Vi rút có thể đang nhân lên');
    expect(s45End.html).not.toContain('Có người không có biểu hiện');

    // S46: "nhân lên" (viral_rise) / "khỏe" (feeling_flat).
    const s46 = byId('S46');
    const s46End = renderFixtureSceneWithTimeline(
      s46,
      [
        {word: 'nhân lên', action: 'viral_rise'},
        {word: 'khỏe', action: 'feeling_flat'},
      ],
      s46.duration_frames - 1,
    );
    expect(s46End.renderedLabels).toEqual(['viral_rise', 'feeling_flat']);
    expect(s46End.html).toContain('data-lane="signal-tracks"');
    expect(s46End.html).toContain('Vi rút có thể đang nhân lên');
    expect(s46End.html).toContain('Cảm giác của bạn');
    expect(s46End.html).not.toContain('Trong 72 giờ: có thể bắt đầu PEP');
    expect(s46End.html).not.toContain('Có người không có biểu hiện');

    // S47: "hai đến bốn tuần" (symptom_focus) highlights 2–4w band and displays its label.
    const s47 = byId('S47');
    const s47End = renderFixtureSceneWithTimeline(
      s47,
      [{word: 'hai đến bốn tuần', action: 'symptom_focus'}],
      s47.duration_frames - 1,
    );
    expect(s47End.renderedLabels).toEqual(['symptom_band']);
    expect(s47End.html).toContain('data-cue="symptom_focus"');
    expect(s47End.html).toContain('2–4 tuần: có thể có biểu hiện giống cúm');
    expect(s47End.html).not.toContain('data-lane="signal-tracks"');
    expect(s47End.html).not.toContain('Có người không có biểu hiện');

    // S48: "Có người không" (no_symptom) shows absent-symptom label below dimmed 2–4w band, keeps viral rise curve.
    const s48 = byId('S48');
    const s48End = renderFixtureSceneWithTimeline(
      s48,
      [{word: 'Có người không', action: 'no_symptom'}],
      s48.duration_frames - 1,
    );
    expect(s48End.renderedLabels).toEqual(['no_symptom']);
    expect(s48End.html).toContain('Có người không có biểu hiện');
    expect(extractAttrOpacity(s48End.html, 'data-band="symptom"')).toBeLessThanOrEqual(0.35);
    expect(extractAttrOpacity(s48End.html, 'data-curve="viral_rise"')).toBe(1);
    expect(extractLayer(s48End.html, 'symptom-window-band')).not.toContain('<circle');

    // Reveal-then-still inside ScaleChain on real fixture S48 after cue completes (frames 100 vs 150).
    const s48AfterA = renderFixtureSceneWithTimeline(
      s48,
      [{word: 'Có người không', action: 'no_symptom'}],
      100,
    );
    const s48AfterB = renderFixtureSceneWithTimeline(
      s48,
      [{word: 'Có người không', action: 'no_symptom'}],
      150,
    );
    const extractSvg = (markup: string) => markup.match(/<svg[\s\S]*<\/svg>/)?.[0] ?? '';
    expect(extractSvg(s48AfterA.html)).not.toBe('');
    expect(extractSvg(s48AfterB.html)).toBe(extractSvg(s48AfterA.html));
  });
});
