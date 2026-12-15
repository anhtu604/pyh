import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  ActivatedCharcoalAdsorption,
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  LABELS,
} from './ActivatedCharcoalAdsorption';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const LAYERS = [
  'intestinal-lumen',
  'intestinal-epithelium',
  'charcoal-granule',
  'charcoal-pores',
  'adsorbed-molecules',
  'mucosal-absorption',
  'affinity-comparison',
  'non-binding-pass',
] as const;

describe('ActivatedCharcoalAdsorption', () => {
  it('uses square 560x560 viewBox with >= 75% coverage and no gradients or filters', () => {
    const svg = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption state="normal" severity={0} />,
    );
    expect(svg).toContain('viewBox="0 0 560 560"');
    expect(svg).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=|NaN/i);

    expect(CONTENT_BOX.left).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.top).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.left + CONTENT_BOX.width).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.top + CONTENT_BOX.height).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.width / 560).toBeGreaterThanOrEqual(0.75);
    expect(CONTENT_BOX.height / 560).toBeGreaterThanOrEqual(0.75);
  });

  it('renders all declared layers in back-to-front order', () => {
    const svg = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption state="diseased" severity={1} />,
    );
    let lastIndex = -1;
    for (const layer of LAYERS) {
      const idx = svg.indexOf(`data-layer="${layer}"`);
      expect(idx, `missing layer ${layer}`).toBeGreaterThan(lastIndex);
      lastIndex = idx;
    }
  });

  it('defaults missing cues to 1 and toggles each cue independently (0 hidden, 1 visible)', () => {
    expect(CUE_ACTIONS).toEqual(['pores', 'bind', 'absorb', 'affinity', 'pass']);

    const fullDefault = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption state="normal" severity={0} />,
    );
    for (const action of CUE_ACTIONS) {
      expect(fullDefault).toContain(`data-cue="${action}"`);
    }

    const zeroCues = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 0]));
    const none = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption
        state="normal"
        severity={0}
        cueProgress={zeroCues}
      />,
    );
    for (const action of CUE_ACTIONS) {
      expect(none).not.toContain(`data-cue="${action}"`);
    }

    for (const active of CUE_ACTIONS) {
      const single = renderToStaticMarkup(
        <ActivatedCharcoalAdsorption
          state="normal"
          severity={0}
          cueProgress={{...zeroCues, [active]: 1}}
        />,
      );
      expect(single).toContain(`data-cue="${active}"`);
      for (const other of CUE_ACTIONS) {
        if (other !== active) {
          expect(single).not.toContain(`data-cue="${other}"`);
        }
      }
    }
  });

  it('renders identical static markup across different frames with the same props', () => {
    const props = {
      state: 'diseased' as const,
      severity: 0.7,
      cueProgress: {pores: 1, bind: 1, absorb: 1, affinity: 1, pass: 1},
      visibleLabels: Object.keys(LABELS),
    };
    clock.frame = 0;
    const frame0 = renderToStaticMarkup(<ActivatedCharcoalAdsorption {...props} />);
    clock.frame = 90;
    const frame90 = renderToStaticMarkup(<ActivatedCharcoalAdsorption {...props} />);
    expect(frame90).toBe(frame0);
  });

  it('declares required focus regions and non-overlapping labels within bounds', () => {
    for (const key of ['overview', 'pores', 'compare', 'free_pool'] as const) {
      expect(FOCUS_REGIONS).toHaveProperty(key);
    }
    for (const region of Object.values(FOCUS_REGIONS)) {
      expect(region.left).toBeGreaterThanOrEqual(0);
      expect(region.top).toBeGreaterThanOrEqual(0);
      expect(region.left + region.width).toBeLessThanOrEqual(560);
      expect(region.top + region.height).toBeLessThanOrEqual(560);
    }

    const entries = Object.entries(LABELS);
    expect(entries.length).toBeLessThanOrEqual(6);
    entries.forEach(([id, a], idx) => {
      expect(a.region in FOCUS_REGIONS, `${id} region`).toBe(true);
      expect(a.x).toBeGreaterThanOrEqual(0);
      expect(a.y).toBeGreaterThanOrEqual(0);
      expect(a.x + a.width).toBeLessThanOrEqual(560);
      expect(a.y + a.height).toBeLessThanOrEqual(560);
      for (const [otherId, b] of entries.slice(idx + 1)) {
        const overlaps =
          a.x < b.x + b.width &&
          a.x + a.width > b.x &&
          a.y < b.y + b.height &&
          a.y + a.height > b.y;
        expect(overlaps, `${id} overlaps ${otherId}`).toBe(false);
      }
    });

    const labeled = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption
        state="normal"
        severity={0}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    for (const [id, label] of entries) {
      expect(labeled).toContain(`data-label="${id}"`);
      expect(labeled).toContain(label.text);
      expect(labeled).toContain(`data-leader="${id}"`);
    }

    const ariaLabel = labeled.match(/aria-label="([^"]*)"/)?.[1] ?? '';
    const visibleText = [
      ariaLabel,
      labeled.replace(/<[^>]+>/g, ' '),
      ...Object.values(LABELS).map((l) => l.text),
    ].join(' ');
    expect(visibleText).not.toContain('%');
    expect(visibleText).not.toMatch(
      /\b(paracetamol|carbamazepine|apixaban|ethanol|methanol|lithium)\b/i,
    );
  });

  it('renders pores as bright hollow cavities with dark walls and separates outer vs inner-pore bound molecules', () => {
    const svg = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption
        state="normal"
        severity={0}
        cueProgress={{pores: 1, bind: 1, absorb: 0, affinity: 0, pass: 0}}
      />,
    );
    const poreLayerMatch = svg.match(
      /<g[^>]*data-layer="charcoal-pores"[^>]*>([\s\S]*?)<\/g>\s*<g[^>]*data-layer="adsorbed-molecules"/,
    );
    expect(poreLayerMatch).not.toBeNull();
    const poreLayer = poreLayerMatch?.[1] ?? '';
    const cavityFills = [...poreLayer.matchAll(/data-pore-cavity="true"[^>]*fill="(#[0-9A-Fa-f]{6})"/g)].map(
      (m) => m[1],
    );
    expect(cavityFills.length).toBeGreaterThanOrEqual(5);
    // Bright hollow cavity fill must be distinctly lighter than dark charcoal (#263238)
    for (const hex of cavityFills) {
      const r = parseInt(hex.slice(1, 3), 16);
      const g = parseInt(hex.slice(3, 5), 16);
      const b = parseInt(hex.slice(5, 7), 16);
      expect((r + g + b) / 3).toBeGreaterThan(170);
    }
    expect(poreLayer).toContain('stroke="#0A1C2E"');

    const outerMatches = svg.match(/data-molecule-location="outer"/g) ?? [];
    const innerMatches = svg.match(/data-molecule-location="inner-pore"/g) ?? [];
    expect(outerMatches.length).toBeGreaterThanOrEqual(4);
    expect(innerMatches.length).toBeGreaterThanOrEqual(6);
  });
});
