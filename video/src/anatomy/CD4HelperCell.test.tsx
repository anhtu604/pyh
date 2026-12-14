import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  CD4HelperCell,
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  LABELS,
} from './CD4HelperCell';

const clock = vi.hoisted(() => ({frame: 90}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const countShapes = (svg: string): number =>
  (svg.match(/<(?:path|rect|circle|ellipse|polygon)\b/g) ?? []).length;

const uniqueHexFills = (svg: string): Set<string> =>
  new Set(Array.from(svg.matchAll(/\bfill="(#[0-9A-Fa-f]{6})"/g), (m) => m[1].toUpperCase()));

const extractLayerMarkup = (markup: string, layer: string): string => {
  const token = `<g data-layer="${layer}"`;
  const start = markup.indexOf(token);
  if (start === -1) return '';
  let depth = 0;
  let pos = start;
  while (pos < markup.length) {
    const nextOpen = markup.indexOf('<g', pos);
    const nextClose = markup.indexOf('</g>', pos);
    if (nextClose === -1) break;
    if (nextOpen !== -1 && nextOpen < nextClose) {
      const charAfter = markup[nextOpen + 2];
      if (charAfter === ' ' || charAfter === '>') {
        depth += 1;
      }
      pos = nextOpen + 2;
    } else {
      depth -= 1;
      pos = nextClose + 4;
      if (depth === 0) {
        return markup.slice(start, pos);
      }
    }
  }
  return markup.slice(start);
};

describe('CD4HelperCell', () => {
  it('keeps viral approach hidden in normal state and when target cue is zero, showing it in diseased target state', () => {
    clock.frame = 90;
    const normal = renderToStaticMarkup(<CD4HelperCell state="normal" severity={1} />);
    const normalWithCue = renderToStaticMarkup(
      <CD4HelperCell state="normal" severity={1} cueProgress={{highlight_cd4: 0, signal: 0, target: 1}} />,
    );
    const diseasedTargetZero = renderToStaticMarkup(
      <CD4HelperCell state="diseased" severity={1} cueProgress={{highlight_cd4: 0, signal: 0, target: 0}} />,
    );
    const diseasedTargetOne = renderToStaticMarkup(
      <CD4HelperCell state="diseased" severity={1} cueProgress={{highlight_cd4: 0, signal: 0, target: 1}} />,
    );
    const diseasedAuto = renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />);

    expect(normal).toContain('data-layer="viral-approach"');
    expect(normal).not.toContain('data-hiv-virion="true"');
    expect(normal).not.toContain('data-process-arrow="true"');
    expect(normalWithCue).not.toContain('data-hiv-virion="true"');

    expect(diseasedTargetZero).toContain('data-layer="viral-approach"');
    expect(diseasedTargetZero).not.toContain('data-hiv-virion="true"');
    expect(diseasedTargetZero).not.toContain('data-process-arrow="true"');

    expect(diseasedTargetOne).toContain('data-hiv-virion="true"');
    expect(diseasedTargetOne).toContain('data-process-arrow="true"');
    expect((diseasedTargetOne.match(/data-hiv-virion="true"/g) ?? []).length).toBeGreaterThanOrEqual(2);

    expect(diseasedAuto).toContain('data-hiv-virion="true"');
    expect(diseasedAuto).toContain('data-process-arrow="true"');
  });

  it('controls highlight_cd4, signal, and target cues independently', () => {
    clock.frame = 90;
    const renderCues = (highlight_cd4: number, signal: number, target: number) =>
      renderToStaticMarkup(
        <CD4HelperCell
          state="diseased"
          severity={1}
          cueProgress={{highlight_cd4, signal, target}}
        />,
      );

    const none = renderCues(0, 0, 0);
    expect(none).not.toContain('data-cd4-highlight="true"');
    expect(none).not.toContain('data-immune-signal="true"');
    expect(none).not.toContain('data-hiv-virion="true"');

    const onlyCd4 = renderCues(1, 0, 0);
    expect(onlyCd4).toContain('data-cd4-highlight="true"');
    expect(onlyCd4).not.toContain('data-immune-signal="true"');
    expect(onlyCd4).not.toContain('data-hiv-virion="true"');

    const onlySignal = renderCues(0, 1, 0);
    expect(onlySignal).not.toContain('data-cd4-highlight="true"');
    expect(onlySignal).toContain('data-immune-signal="true"');
    expect(onlySignal).not.toContain('data-hiv-virion="true"');

    const onlyTarget = renderCues(0, 0, 1);
    expect(onlyTarget).not.toContain('data-cd4-highlight="true"');
    expect(onlyTarget).not.toContain('data-immune-signal="true"');
    expect(onlyTarget).toContain('data-hiv-virion="true"');
  });

  it('renders all 6 anatomical layers in back-to-front order and satisfies flat-craft rules', () => {
    clock.frame = 90;
    const normal = renderToStaticMarkup(<CD4HelperCell state="normal" severity={0} />);
    const diseased = renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />);

    const expectedLayers = [
      'sample-window',
      'helper-t-cell',
      'cell-nucleus',
      'cell-organelles',
      'cd4-receptors',
      'viral-approach',
    ] as const;

    let lastPos = -1;
    for (const layer of expectedLayers) {
      expect(normal).toContain(`data-layer="${layer}"`);
      const pos = diseased.indexOf(`data-layer="${layer}"`);
      expect(pos).toBeGreaterThan(lastPos);
      lastPos = pos;
    }

    for (const markup of [normal, diseased]) {
      expect(markup).not.toMatch(/<(?:linearGradient|radialGradient|filter)\b|filter=/i);
      expect(markup).not.toMatch(/\brgba?\(/i);
      expect(markup).not.toMatch(/<text|NaN/);
    }

    expect(countShapes(normal)).toBeGreaterThanOrEqual(45);
    expect(countShapes(diseased)).toBeGreaterThanOrEqual(65);
    expect(uniqueHexFills(diseased).size).toBeGreaterThanOrEqual(8);

    for (const primaryLayer of ['sample-window', 'helper-t-cell', 'cell-nucleus', 'cd4-receptors']) {
      const slice = extractLayerMarkup(diseased, primaryLayer);
      expect(slice.length).toBeGreaterThan(0);
      expect(uniqueHexFills(slice).size).toBeGreaterThanOrEqual(3);
    }

    expect((diseased.match(/data-cd4-receptor="true"/g) ?? []).length).toBe(10);
  });

  it('keeps CONTENT_BOX >= 75% of 560, FOCUS_REGIONS and LABELS valid/non-overlapping, and renders annotations', () => {
    expect(CUE_ACTIONS).toEqual(['highlight_cd4', 'signal', 'target']);
    expect(CONTENT_BOX.width / 560).toBeGreaterThanOrEqual(0.75);
    expect(CONTENT_BOX.height / 560).toBeGreaterThanOrEqual(0.75);

    for (const {left, top, width, height} of Object.values(FOCUS_REGIONS)) {
      expect(left).toBeGreaterThanOrEqual(0);
      expect(top).toBeGreaterThanOrEqual(0);
      expect(left + width).toBeLessThanOrEqual(560);
      expect(top + height).toBeLessThanOrEqual(560);
    }

    const labelList = Object.values(LABELS);
    labelList.forEach(({region, x, y, width, height, anchor}, idx) => {
      expect(region in FOCUS_REGIONS).toBe(true);
      expect(x).toBeGreaterThanOrEqual(0);
      expect(y).toBeGreaterThanOrEqual(0);
      expect(x + width).toBeLessThanOrEqual(560);
      expect(y + height).toBeLessThanOrEqual(560);
      expect(anchor[0]).toBeGreaterThanOrEqual(0);
      expect(anchor[0]).toBeLessThanOrEqual(560);
      expect(anchor[1]).toBeGreaterThanOrEqual(0);
      expect(anchor[1]).toBeLessThanOrEqual(560);
      for (const other of labelList.slice(idx + 1)) {
        expect(
          x + width <= other.x ||
            other.x + other.width <= x ||
            y + height <= other.y ||
            other.y + other.height <= y,
        ).toBe(true);
      }
    });

    const annotated = renderToStaticMarkup(
      <CD4HelperCell state="diseased" severity={1} visibleLabels={Object.keys(LABELS)} />,
    );
    for (const [id, label] of Object.entries(LABELS)) {
      expect(annotated).toContain(`data-label="${id}"`);
      expect(annotated).toContain(label.text);
      expect(annotated).toContain(`data-leader="${id}"`);
    }
  });

  it('advances deterministically across frames and reproduces identical output for the same frame', () => {
    clock.frame = 0;
    const f0 = renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />);
    const n0 = renderToStaticMarkup(<CD4HelperCell state="normal" severity={0} />);

    clock.frame = 60;
    const f60 = renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />);
    const n60 = renderToStaticMarkup(<CD4HelperCell state="normal" severity={0} />);

    clock.frame = 0;
    expect(renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />)).toBe(f0);
    expect(renderToStaticMarkup(<CD4HelperCell state="normal" severity={0} />)).toBe(n0);

    // Diseased: the virion approach is a one-way reveal (2.2 s), so 0 s and 2 s still differ.
    expect(f60).not.toBe(f0);
    // FX2 (bác sĩ 2026-12-12, 1a): no breathing/spin/signal loop, so the normal cell is still.
    expect(n60).toBe(n0);
    clock.frame = 120;
    const f120 = renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />);
    clock.frame = 180;
    expect(renderToStaticMarkup(<CD4HelperCell state="diseased" severity={1} />)).toBe(f120);
  });
});
