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
  NON_BINDING_MOLECULES,
  labelsForCues,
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

  it('defaults missing cues to 1, hides all at 0, and preserves structural pores/bind for later cues', () => {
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

    const expectedVisibleForSingleCue: Record<(typeof CUE_ACTIONS)[number], readonly string[]> = {
      pores: ['pores'],
      bind: ['pores', 'bind'],
      absorb: ['pores', 'bind', 'absorb'],
      affinity: ['pores', 'bind', 'affinity'],
      pass: ['pores', 'bind', 'pass'],
    };

    for (const active of CUE_ACTIONS) {
      const single = renderToStaticMarkup(
        <ActivatedCharcoalAdsorption
          state="normal"
          severity={0}
          cueProgress={{...zeroCues, [active]: 1}}
        />,
      );
      const expectedVisible = expectedVisibleForSingleCue[active];
      for (const action of CUE_ACTIONS) {
        if (expectedVisible.includes(action)) {
          expect(single, `single cue ${active} should show ${action}`).toContain(`data-cue="${action}"`);
        } else {
          expect(single, `single cue ${active} should hide ${action}`).not.toContain(`data-cue="${action}"`);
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
      expect(a.x).toBeGreaterThanOrEqual(CONTENT_BOX.left);
      expect(a.y).toBeGreaterThanOrEqual(CONTENT_BOX.top);
      expect(a.x + a.width).toBeLessThanOrEqual(CONTENT_BOX.left + CONTENT_BOX.width);
      expect(a.y + a.height).toBeLessThanOrEqual(CONTENT_BOX.top + CONTENT_BOX.height);
      for (const [otherId, b] of entries.slice(idx + 1)) {
        const overlaps =
          a.x < b.x + b.width &&
          a.x + a.width > b.x &&
          a.y < b.y + b.height &&
          a.y + a.height > b.y;
        expect(overlaps, `${id} overlaps ${otherId}`).toBe(false);
      }
    });

    // Anchor adsorption points directly to a bound yellow molecule inside the lower pore ([386, 348]).
    expect(LABELS.adsorption.anchor).toEqual([386, 348]);

    // Anchor capillary nằm ngoài hộp nhãn của chính nó và nằm trên dải mao mạch (|y - 490| <= 10, 64 <= x <= 268)
    const cap = LABELS.capillary;
    const [capAx, capAy] = cap.anchor;
    const capAnchorInsideBox =
      capAx >= cap.x &&
      capAx <= cap.x + cap.width &&
      capAy >= cap.y &&
      capAy <= cap.y + cap.height;
    expect(capAnchorInsideBox, 'capillary anchor must be outside its label box').toBe(false);
    expect(Math.abs(capAy - 490)).toBeLessThanOrEqual(10);
    expect(capAx).toBeGreaterThanOrEqual(64);
    expect(capAx).toBeLessThanOrEqual(268);

    // Anchor non_binding trùng tâm to của một phần tử trong NON_BINDING_MOLECULES (sai số <= 2)
    const [nbAx, nbAy] = LABELS.non_binding.anchor;
    const matchesNonBindingTarget = NON_BINDING_MOLECULES.some(
      (m) => Math.hypot(nbAx - m.to[0], nbAy - m.to[1]) <= 2,
    );
    expect(
      matchesNonBindingTarget,
      'non_binding anchor must align with a NON_BINDING_MOLECULES target center',
    ).toBe(true);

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

  // PB-N01 PR2-01, 2026-12-16: S21-S24 real storyboard rev 002 cue progression & label alignment
  it('keeps structural pores/adsorbed layers and aligns visible labels across S21-S24', () => {
    const allLabels = Object.keys(LABELS);
    const sceneCues = {
      S21: {pores: 1, bind: 1, absorb: 0, affinity: 0, pass: 0},
      S22: {pores: 0, bind: 1, absorb: 1, affinity: 0, pass: 0},
      S23: {pores: 0, bind: 0, absorb: 0, affinity: 1, pass: 0},
      S24: {pores: 0, bind: 0, absorb: 0, affinity: 0, pass: 1},
    } as const;

    const layerMarkup = (svg: string, layer: string, nextLayer: string): string => {
      const pattern = new RegExp(
        `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)<\\/g>\\s*<g[^>]*data-layer="${nextLayer}"`,
      );
      return svg.match(pattern)?.[1] ?? '';
    };

    const cueOpacity = (markup: string, cue: string): number => {
      const match = markup.match(new RegExp(`<g[^>]*data-cue="${cue}"[^>]*opacity="([^"]+)"`));
      return match ? Number(match[1]) : 0;
    };

    const renderScene = (
      cueProgress?: Record<string, number>,
      visibleLabels: readonly string[] = allLabels,
    ) =>
      renderToStaticMarkup(
        <ActivatedCharcoalAdsorption
          state="diseased"
          severity={0.8}
          cueProgress={cueProgress}
          visibleLabels={visibleLabels}
        />,
      );

    // S21: pores + bind with scene labels (no non_binding requested -> pass stays hidden)
    const s21Labels = ['charcoal', 'pores', 'adsorption'] as const;
    const s21 = renderScene(sceneCues.S21, s21Labels);
    expect(cueOpacity(layerMarkup(s21, 'charcoal-pores', 'adsorbed-molecules'), 'pores')).toBeGreaterThan(0);
    expect(cueOpacity(layerMarkup(s21, 'adsorbed-molecules', 'mucosal-absorption'), 'bind')).toBeGreaterThan(0);
    expect(s21).not.toContain('data-label="non_binding"');
    expect(s21).not.toContain('data-cue="pass"');

    // S22: pores + bind + absorb with scene labels (no non_binding requested)
    const s22Labels = ['charcoal', 'pores', 'adsorption', 'absorption', 'capillary'] as const;
    const s22 = renderScene(sceneCues.S22, s22Labels);
    expect(cueOpacity(layerMarkup(s22, 'charcoal-pores', 'adsorbed-molecules'), 'pores')).toBeGreaterThan(0);
    expect(cueOpacity(layerMarkup(s22, 'adsorbed-molecules', 'mucosal-absorption'), 'bind')).toBeGreaterThan(0);
    expect(cueOpacity(layerMarkup(s22, 'mucosal-absorption', 'affinity-comparison'), 'absorb')).toBeGreaterThan(0);
    expect(s22).not.toContain('data-label="non_binding"');
    expect(s22).not.toContain('data-cue="pass"');

    // Đầu cảnh S22: absorb mới bắt đầu (0.05), bind = 0 -> adsorbed-molecules vẫn opacity = 1
    const s22Start = renderScene({pores: 0, bind: 0, absorb: 0.05, affinity: 0, pass: 0}, s22Labels);
    expect(
      cueOpacity(layerMarkup(s22Start, 'adsorbed-molecules', 'mucosal-absorption'), 'bind'),
    ).toBe(1);

    // Đầu cảnh S23: bind = 0.05, affinity = 0.05 -> chất bám vẫn opacity = 1
    const s23Start = renderScene({pores: 0, bind: 0.05, absorb: 0, affinity: 0.05, pass: 0}, s21Labels);
    expect(
      cueOpacity(layerMarkup(s23Start, 'adsorbed-molecules', 'mucosal-absorption'), 'bind'),
    ).toBe(1);

    // S23: pores + adsorbed molecules remain visible (opacity > 0), pores & adsorption labels on, no non_binding
    const s23 = renderScene(sceneCues.S23, s21Labels);
    const s23Pores = layerMarkup(s23, 'charcoal-pores', 'adsorbed-molecules');
    const s23Adsorbed = layerMarkup(s23, 'adsorbed-molecules', 'mucosal-absorption');
    expect(cueOpacity(s23Pores, 'pores')).toBeGreaterThan(0);
    expect(cueOpacity(s23Adsorbed, 'bind')).toBeGreaterThan(0);
    expect(s23Adsorbed).toContain('data-molecule-location="outer"');
    expect(s23Adsorbed).toContain('data-molecule-location="inner-pore"');
    expect(s23).toContain('data-label="pores"');
    expect(s23).toContain('data-label="adsorption"');
    expect(s23).not.toContain('data-label="non_binding"');

    // S24: pores + adsorbed molecules + non-binding triangles, non_binding label on
    const s24Labels = ['charcoal', 'pores', 'adsorption', 'non_binding'] as const;
    const s24 = renderScene(sceneCues.S24, s24Labels);
    const s24Pass = layerMarkup(s24, 'non-binding-pass', 'annotations');
    expect(cueOpacity(layerMarkup(s24, 'charcoal-pores', 'adsorbed-molecules'), 'pores')).toBeGreaterThan(0);
    expect(cueOpacity(layerMarkup(s24, 'adsorbed-molecules', 'mucosal-absorption'), 'bind')).toBeGreaterThan(0);
    expect(cueOpacity(s24Pass, 'pass')).toBeGreaterThan(0);
    expect(s24Pass).toContain('<polygon');
    expect(s24).toContain('data-label="non_binding"');

    // FX.25 unified rule: every requested label guarantees its graphic layer is drawn (opacity > 0)
    const labelCueRequirements: Record<string, {layer: string; nextLayer: string; cue: string} | null> = {
      charcoal: null,
      pores: {layer: 'charcoal-pores', nextLayer: 'adsorbed-molecules', cue: 'pores'},
      adsorption: {layer: 'adsorbed-molecules', nextLayer: 'mucosal-absorption', cue: 'bind'},
      absorption: {layer: 'mucosal-absorption', nextLayer: 'affinity-comparison', cue: 'absorb'},
      capillary: {layer: 'mucosal-absorption', nextLayer: 'affinity-comparison', cue: 'absorb'},
      non_binding: {layer: 'non-binding-pass', nextLayer: 'annotations', cue: 'pass'},
    };

    for (const [sceneId, cues] of Object.entries(sceneCues)) {
      const svg = renderScene(cues, allLabels);
      const renderedLabels = [...svg.matchAll(/data-label="([^"]+)"/g)].map((m) => m[1]);
      expect(renderedLabels, `${sceneId} labels match labelsForCues`).toEqual(
        labelsForCues(allLabels, cues),
      );
      for (const labelId of renderedLabels) {
        const req = labelCueRequirements[labelId];
        if (!req) {
          expect(svg, `${sceneId} label ${labelId} target exists`).toContain(
            `data-label-target="${labelId}"`,
          );
        } else {
          const markup = layerMarkup(svg, req.layer, req.nextLayer);
          expect(
            cueOpacity(markup, req.cue),
            `${sceneId} label ${labelId} needs ${req.layer} opacity > 0`,
          ).toBeGreaterThan(0);
        }
      }
    }

    // labelsForCues never adds labels outside the scene's requested visibleLabels
    expect(labelsForCues(['charcoal', 'pores'], sceneCues.S21)).toEqual(['charcoal', 'pores']);
    expect(labelsForCues(['charcoal', 'non_binding'], sceneCues.S24)).toEqual([
      'charcoal',
      'non_binding',
    ]);

    // cueProgress undefined keeps all layers and requested labels visible
    const undefinedSvg = renderScene(undefined);
    for (const action of CUE_ACTIONS) {
      expect(cueOpacity(undefinedSvg, action)).toBeGreaterThan(0);
    }
    expect(labelsForCues(allLabels, undefined)).toEqual(allLabels);
  });

  it('shows structural pores/adsorbed layers at opacity 1 when requested via visibleLabels even at zero cues', () => {
    const zeroCues = {pores: 0, bind: 0, absorb: 0, affinity: 0, pass: 0};

    const layerMarkup = (svg: string, layer: string, nextLayer: string): string => {
      const pattern = new RegExp(
        `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)<\\/g>\\s*<g[^>]*data-layer="${nextLayer}"`,
      );
      return svg.match(pattern)?.[1] ?? '';
    };

    const cueOpacity = (markup: string, cue: string): number => {
      const match = markup.match(new RegExp(`<g[^>]*data-cue="${cue}"[^>]*opacity="([^"]+)"`));
      return match ? Number(match[1]) : 0;
    };

    const withStructuralLabels = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption
        state="diseased"
        severity={0.8}
        cueProgress={zeroCues}
        visibleLabels={['charcoal', 'pores', 'adsorption']}
      />,
    );
    expect(
      cueOpacity(layerMarkup(withStructuralLabels, 'charcoal-pores', 'adsorbed-molecules'), 'pores'),
    ).toBe(1);
    expect(
      cueOpacity(layerMarkup(withStructuralLabels, 'adsorbed-molecules', 'mucosal-absorption'), 'bind'),
    ).toBe(1);
    expect(withStructuralLabels).toContain('data-label="pores"');
    expect(withStructuralLabels).toContain('data-label="adsorption"');

    const charcoalOnly = renderToStaticMarkup(
      <ActivatedCharcoalAdsorption
        state="diseased"
        severity={0.8}
        cueProgress={zeroCues}
        visibleLabels={['charcoal']}
      />,
    );
    expect(charcoalOnly).not.toContain('data-cue="pores"');
    expect(charcoalOnly).not.toContain('data-cue="bind"');
    expect(charcoalOnly).not.toContain('data-label="pores"');
    expect(charcoalOnly).not.toContain('data-label="adsorption"');
  });
});
