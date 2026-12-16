import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  LABELS,
  REVEAL_WINDOW_RATIO,
  SmallIntestinalEpitheliumAndCapillaries,
  revealEase,
} from './SmallIntestinalEpitheliumAndCapillaries';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const LAYERS = [
  'stage-frame',
  'intestinal-lumen',
  'intestinal-epithelium',
  'submucosal-capillaries',
  'mucosal-absorption',
  'charcoal-adsorption-barrier',
] as const;

describe('SmallIntestinalEpitheliumAndCapillaries', () => {
  it('uses square 560x560 viewBox with >= 75% coverage and no gradients or filters', () => {
    const svg = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries state="normal" severity={0} />,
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
      <SmallIntestinalEpitheliumAndCapillaries state="diseased" severity={1} />,
    );
    let lastIndex = -1;
    for (const layer of LAYERS) {
      const idx = svg.indexOf(`data-layer="${layer}"`);
      expect(idx, `missing layer ${layer}`).toBeGreaterThan(lastIndex);
      lastIndex = idx;
    }
  });

  it('defaults missing cues to 1 and toggles each cue independently in narrative order', () => {
    expect(CUE_ACTIONS).toEqual([
      'lumen',
      'epithelium',
      'capillary',
      'absorb',
      'charcoal_bind',
    ]);

    const fullDefault = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries state="normal" severity={0} />,
    );
    for (const action of CUE_ACTIONS) {
      expect(fullDefault).toContain(`data-cue="${action}"`);
    }

    const zeroCues = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 0]));
    const none = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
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
        <SmallIntestinalEpitheliumAndCapillaries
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

  it('finishes reveal within <= 0.6s (REVEAL_WINDOW_RATIO = 0.4 on 45f cue) and stays identical afterwards', () => {
    expect(REVEAL_WINDOW_RATIO).toBeLessThanOrEqual(0.4);
    expect(revealEase(0)).toBe(0);
    expect(revealEase(REVEAL_WINDOW_RATIO / 2)).toBeGreaterThan(0);
    expect(revealEase(REVEAL_WINDOW_RATIO / 2)).toBeLessThan(1);
    expect(revealEase(REVEAL_WINDOW_RATIO)).toBe(1);
    expect(revealEase(0.75)).toBe(1);
    expect(revealEase(1)).toBe(1);

    // At 18/45 = 0.4 (0.60 s at 30 fps) vs 30/45 vs 45/45: markup must be bit-for-bit identical.
    const cuesAt06s = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 18 / 45]));
    const cuesMidHold = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 30 / 45]));
    const cuesFull = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 1]));

    const at06s = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesAt06s}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    const atHold = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesMidHold}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    const atFull = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesFull}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    expect(atHold).toBe(at06s);
    expect(atFull).toBe(at06s);

    // Mid-entrance (9/45 = 0.2 = 0.30 s) without label forcing must differ from both 0 and settled 0.60 s.
    const cuesAt03s = Object.fromEntries(CUE_ACTIONS.map((a) => [a, 9 / 45]));
    const at03sNoLabels = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesAt03s}
      />,
    );
    const at06sNoLabels = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesAt06s}
      />,
    );
    expect(at03sNoLabels).not.toBe(at06sNoLabels);

    // FX.25: when all labels ARE requested at mid-entrance, targets are drawn in full (opacity 1).
    const at03sLabeled = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries
        state="diseased"
        severity={0.6}
        cueProgress={cuesAt03s}
        visibleLabels={Object.keys(LABELS)}
      />,
    );
    expect(at03sLabeled).toBe(at06s);
  });

  it('renders identical static markup across different frames after reveal (no drift, loop, or pulse)', () => {
    const props = {
      state: 'diseased' as const,
      severity: 0.7,
      cueProgress: {
        lumen: 1,
        epithelium: 1,
        capillary: 1,
        absorb: 1,
        charcoal_bind: 1,
      },
      visibleLabels: Object.keys(LABELS),
    };
    clock.frame = 0;
    const frame0 = renderToStaticMarkup(<SmallIntestinalEpitheliumAndCapillaries {...props} />);
    clock.frame = 30;
    const frame30 = renderToStaticMarkup(<SmallIntestinalEpitheliumAndCapillaries {...props} />);
    clock.frame = 120;
    const frame120 = renderToStaticMarkup(<SmallIntestinalEpitheliumAndCapillaries {...props} />);
    clock.frame = 660;
    const frame660 = renderToStaticMarkup(<SmallIntestinalEpitheliumAndCapillaries {...props} />);
    expect(frame30).toBe(frame0);
    expect(frame120).toBe(frame0);
    expect(frame660).toBe(frame0);
  });

  it('declares bounded focus regions, non-overlapping Vietnamese labels, and qualitative-only text', () => {
    for (const key of ['overview', 'lumen', 'epithelium', 'capillary', 'absorption', 'charcoal'] as const) {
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
      expect(a.x).toBeGreaterThanOrEqual(28);
      expect(a.y).toBeGreaterThanOrEqual(28);
      expect(a.x + a.width).toBeLessThanOrEqual(532);
      expect(a.y + a.height).toBeLessThanOrEqual(532);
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
      <SmallIntestinalEpitheliumAndCapillaries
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
      /\b(vitamin\s*c|paracetamol|carbamazepine|apixaban|ethanol|methanol|lithium)\b/i,
    );
  });

  it('draws polarized enterocytes with microvilli, sub-epithelial capillaries, and charcoal retained strictly above the epithelium', () => {
    const svg = renderToStaticMarkup(
      <SmallIntestinalEpitheliumAndCapillaries state="diseased" severity={0.6} />,
    );
    const enterocytes = svg.match(/data-enterocyte="\d+"/g) ?? [];
    const microvilli = svg.match(/data-microvilli="true"/g) ?? [];
    const tightJunctions = svg.match(/data-tight-junction="true"/g) ?? [];
    expect(enterocytes.length).toBeGreaterThanOrEqual(7);
    expect(microvilli.length).toBe(enterocytes.length);
    expect(tightJunctions.length).toBe(enterocytes.length - 1);
    expect(svg).toContain('data-basement-membrane="true"');
    expect(svg).toContain('data-barrier-stop="true"');

    // Charcoal adsorption layer must stay strictly inside the lumen above microvilli (y < 224).
    const charcoalLayerMatch = svg.match(
      /<g[^>]*data-layer="charcoal-adsorption-barrier"[^>]*>([\s\S]*?)<\/g>\s*<g[^>]*data-layer="annotations"/,
    );
    expect(charcoalLayerMatch).not.toBeNull();
    const charcoalLayer = charcoalLayerMatch?.[1] ?? '';
    const boundCys = [...charcoalLayer.matchAll(/<circle[^>]*cy="([0-9.]+)"/g)].map((m) =>
      parseFloat(m[1]),
    );
    expect(boundCys.length).toBeGreaterThanOrEqual(8);
    for (const cy of boundCys) {
      expect(cy).toBeLessThan(220);
    }

    // Absorption layer must include particles crossing through epithelium and inside capillaries.
    expect(svg).toContain('data-absorb-compartment="epithelium"');
    expect(svg).toContain('data-absorb-compartment="capillary"');
  });
});
