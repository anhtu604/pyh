import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  LABELS,
  PepBlockSteps,
} from './PepBlockSteps';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const LAYERS = [
  'sample-window',
  'host-cell-membrane',
  'host-nucleus',
  'viral-entry',
  'reverse-transcription-block',
  'integration-block',
  'halted-budding',
] as const;

const countShapes = (svg: string) =>
  (svg.match(/<(path|rect|circle|ellipse|polygon)\b/g) ?? []).length;

const uniqueFills = (fragment: string) =>
  new Set(
    (fragment.match(/fill="(#[0-9A-Fa-f]{6})"/g) ?? []).map((m) =>
      m.slice(6, -1).toUpperCase(),
    ),
  );

const extractLayer = (svg: string, layer: string) => {
  const match = svg.match(
    new RegExp(
      `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)(?=<g[^>]*data-layer=|</svg>)`,
    ),
  );
  return match ? match[0] : '';
};

describe('PepBlockSteps', () => {
  it('shows intact host cell and unintegrated DNA in normal state with no active block markers', () => {
    const normal = renderToStaticMarkup(<PepBlockSteps state="normal" severity={1} />);
    expect(normal).toContain('data-state="normal"');
    expect(normal).toContain('data-severity="0"');
    expect(normal).toContain('data-host-dna="intact"');
    expect(normal).not.toContain('data-block=');
    expect(normal).not.toContain('data-step="enter"');
    expect(normal).not.toContain('data-halted-budding=');
    expect(normal).not.toContain('data-process-arrow');
    expect(renderToStaticMarkup(<PepBlockSteps state="normal" severity={0} />)).toBe(normal);
  });

  it('activates enter, block_rt, and block_integrate cues independently in diseased state', () => {
    expect(CUE_ACTIONS).toEqual(['enter', 'block_rt', 'block_integrate']);

    const renderCue = (enter: number, block_rt: number, block_integrate: number) =>
      renderToStaticMarkup(
        <PepBlockSteps
          state="diseased"
          severity={1}
          cueProgress={{enter, block_rt, block_integrate}}
        />,
      );

    const idle = renderCue(0, 0, 0);
    expect(idle).not.toContain('data-step="enter"');
    expect(idle).not.toContain('data-block="rt"');
    expect(idle).not.toContain('data-block="integrate"');
    expect(idle).not.toContain('data-halted-budding="true"');

    const enterOnly = renderCue(1, 0, 0);
    expect(enterOnly).toContain('data-step="enter"');
    expect(enterOnly).toContain('data-process-arrow="true"');
    expect(enterOnly).not.toContain('data-block="rt"');
    expect(enterOnly).not.toContain('data-block="integrate"');
    expect(enterOnly).not.toContain('data-halted-budding="true"');

    const rtOnly = renderCue(0, 1, 0);
    expect(rtOnly).toContain('data-block="rt"');
    expect(rtOnly).toContain('data-halted-budding="true"');
    expect(rtOnly).not.toContain('data-step="enter"');
    expect(rtOnly).not.toContain('data-block="integrate"');

    const integrateOnly = renderCue(0, 0, 1);
    expect(integrateOnly).toContain('data-block="integrate"');
    expect(integrateOnly).toContain('data-halted-budding="true"');
    expect(integrateOnly).not.toContain('data-step="enter"');
    expect(integrateOnly).not.toContain('data-block="rt"');

    const allActive = renderCue(1, 1, 1);
    expect(allActive).toContain('data-step="enter"');
    expect(allActive).toContain('data-block="rt"');
    expect(allActive).toContain('data-block="integrate"');
    expect(allActive).toContain('data-halted-budding="true"');
  });

  it('keeps host DNA unintegrated and renders halted budding with no virion cores when blocks are active', () => {
    const normal = renderToStaticMarkup(<PepBlockSteps state="normal" severity={0} />);
    const diseased = renderToStaticMarkup(<PepBlockSteps state="diseased" severity={1} />);

    const normalNucleus = extractLayer(normal, 'host-nucleus');
    const diseasedNucleus = extractLayer(diseased, 'host-nucleus');
    expect(diseasedNucleus).toContain('data-host-dna="intact"');
    expect(diseasedNucleus).toBe(normalNucleus);

    const haltedBudding = extractLayer(diseased, 'halted-budding');
    expect(haltedBudding).toContain('data-halted-budding="true"');
    expect(haltedBudding).toContain('stroke-dasharray');
    expect(uniqueFills(haltedBudding).size).toBe(0);
  });

  it('includes all 7 data-layer groups in back-to-front order', () => {
    const diseased = renderToStaticMarkup(<PepBlockSteps state="diseased" severity={1} />);
    let lastIndex = -1;
    for (const layer of LAYERS) {
      const marker = `data-layer="${layer}"`;
      const idx = diseased.indexOf(marker);
      expect(idx, `missing ${layer}`).toBeGreaterThan(lastIndex);
      lastIndex = idx;
    }
  });

  it('enforces flat-craft rules, bounds, non-overlapping labels, and deterministic seeking', () => {
    clock.frame = 0;
    const normal = renderToStaticMarkup(<PepBlockSteps state="normal" severity={0} />);
    const diseased = renderToStaticMarkup(<PepBlockSteps state="diseased" severity={1} />);

    for (const svg of [normal, diseased]) {
      expect(svg).toContain('viewBox="0 0 560 560"');
      expect(svg).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=|NaN/i);
    }

    expect(countShapes(normal)).toBeGreaterThanOrEqual(45);
    expect(countShapes(diseased)).toBeGreaterThanOrEqual(65);
    expect(uniqueFills(diseased).size).toBeGreaterThanOrEqual(8);

    for (const primaryLayer of [
      'host-cell-membrane',
      'host-nucleus',
      'reverse-transcription-block',
      'integration-block',
    ]) {
      const fragment = extractLayer(diseased, primaryLayer);
      expect(uniqueFills(fragment).size, `${primaryLayer} distinct tones`).toBeGreaterThanOrEqual(3);
    }

    expect(CONTENT_BOX.left).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.top).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.left + CONTENT_BOX.width).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.top + CONTENT_BOX.height).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.width / 560).toBeGreaterThanOrEqual(0.75);
    expect(CONTENT_BOX.height / 560).toBeGreaterThanOrEqual(0.75);

    for (const region of Object.values(FOCUS_REGIONS)) {
      expect(region.left).toBeGreaterThanOrEqual(0);
      expect(region.top).toBeGreaterThanOrEqual(0);
      expect(region.left + region.width).toBeLessThanOrEqual(560);
      expect(region.top + region.height).toBeLessThanOrEqual(560);
    }

    const labelEntries = Object.entries(LABELS);
    expect(labelEntries.length).toBeLessThanOrEqual(6);
    labelEntries.forEach(([id, a], index) => {
      expect(a.region in FOCUS_REGIONS, `${id} region`).toBe(true);
      expect(a.x).toBeGreaterThanOrEqual(0);
      expect(a.y).toBeGreaterThanOrEqual(0);
      expect(a.x + a.width).toBeLessThanOrEqual(560);
      expect(a.y + a.height).toBeLessThanOrEqual(560);
      for (const [otherId, b] of labelEntries.slice(index + 1)) {
        const overlaps =
          a.x < b.x + b.width &&
          a.x + a.width > b.x &&
          a.y < b.y + b.height &&
          a.y + a.height > b.y;
        expect(overlaps, `${id} overlaps ${otherId}`).toBe(false);
      }
    });

    const labeled = renderToStaticMarkup(
      <PepBlockSteps
        state="diseased"
        severity={1}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    for (const [id, label] of labelEntries) {
      expect(labeled).toContain(`data-label="${id}"`);
      expect(labeled).toContain(label.text);
      expect(labeled).toContain(`data-leader="${id}"`);
    }

    clock.frame = 45;
    const moved = renderToStaticMarkup(<PepBlockSteps state="diseased" severity={1} />);
    expect(moved).toBe(diseased); // FX2 1a: đứng yên, không bob/pulse
    clock.frame = 0;
    expect(renderToStaticMarkup(<PepBlockSteps state="diseased" severity={1} />)).toBe(diseased);
  });

  it('contains no drug names, doses, hours/days, or percentages in visible text, labels, or aria-label', () => {
    const labeled = renderToStaticMarkup(
      <PepBlockSteps
        state="diseased"
        severity={1}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    const ariaLabel = labeled.match(/aria-label="([^"]*)"/)?.[1] ?? '';
    const visibleText = labeled.replace(/<[^>]+>/g, ' ').trim();
    const combinedVisible = [
      ariaLabel,
      visibleText,
      ...Object.values(LABELS).map((l) => l.text),
    ].join(' ');

    expect(combinedVisible).not.toMatch(
      /\b(TDF|3TC|FTC|DTG|BIC|RAL|tenofovir|dolutegravir|emtricitabine|lamivudine|bictegravir)\b/i,
    );
    expect(combinedVisible).not.toMatch(/\b(72|28|24)\b/);
    expect(combinedVisible).not.toContain('%');
  });

  // FX.25: HIV rev 001 real regression case S39
  it('draws HIV virion and blocking shields for requested labels in HIV S39 while keeping unrequested cues hidden', () => {
    // S39 (frame 5783): block_rt cue active (0.8), enter=0 & block_integrate=0, labels ['hiv', 'block_rt', 'block_integrate']
    const s39 = renderToStaticMarkup(
      <PepBlockSteps
        state="diseased"
        severity={0.25}
        cueProgress={{enter: 0, block_rt: 0.8, block_integrate: 0}}
        visibleLabels={['hiv', 'block_rt', 'block_integrate']}
      />,
    );
    for (const id of ['hiv', 'block_rt', 'block_integrate'] as const) {
      expect(s39, `S39 missing target for ${id}`).toContain(`data-label-target="${id}"`);
      expect(s39, `S39 missing label for ${id}`).toContain(`data-label="${id}"`);
    }
    expect(s39).toContain('data-step="enter"');
    expect(s39).toContain('data-block="rt"');
    expect(s39).toContain('data-block="integrate"');

    // Only host_dna requested with all cues 0 -> host_dna target exists, cue-gated steps stay hidden
    const hostOnly = renderToStaticMarkup(
      <PepBlockSteps
        state="diseased"
        severity={0.25}
        cueProgress={{enter: 0, block_rt: 0, block_integrate: 0}}
        visibleLabels={['host_dna']}
      />,
    );
    expect(hostOnly).toContain('data-label-target="host_dna"');
    expect(hostOnly).not.toContain('data-step="enter"');
    expect(hostOnly).not.toContain('data-block="rt"');
    expect(hostOnly).not.toContain('data-block="integrate"');
  });
});
