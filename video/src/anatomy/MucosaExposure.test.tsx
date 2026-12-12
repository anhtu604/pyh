import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  LABELS,
  MucosaExposure,
} from './MucosaExposure';

const clock = vi.hoisted(() => ({frame: 30}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const LAYERS = [
  'sample-window',
  'lamina-propria',
  'capillaries',
  'epithelium',
  'immune-cells',
  'fluid-contact',
] as const;

const PRIMARY_LAYERS = [
  'lamina-propria',
  'capillaries',
  'epithelium',
  'immune-cells',
] as const;

describe('MucosaExposure', () => {
  it('maintains an intact mucosal surface with zero wound, cut, needle, or bleeding markers', () => {
    for (const state of ['normal', 'diseased'] as const) {
      const svg = renderToStaticMarkup(
        <MucosaExposure state={state} severity={state === 'diseased' ? 1 : 0} />,
      );
      expect(svg).toContain('data-intact-surface="true"');
      expect(svg).not.toMatch(/wound|bleed|needle|puncture|cut|tear|lesion|ulcer|rupture/i);
    }
  });

  it('keeps surface contact and process arrow absent in normal and activates them on diseased contact', () => {
    const normal = renderToStaticMarkup(<MucosaExposure state="normal" severity={1} />);
    expect(normal).not.toContain('data-surface-contact="true"');
    expect(normal).not.toContain('data-process-arrow');

    const diseasedDefault = renderToStaticMarkup(
      <MucosaExposure state="diseased" severity={0.8} />,
    );
    expect(diseasedDefault).toContain('data-surface-contact="true"');
    expect(diseasedDefault).toContain('data-process-arrow');

    const diseasedContactCue = renderToStaticMarkup(
      <MucosaExposure state="diseased" severity={1} cueProgress={{contact: 0.5}} />,
    );
    expect(diseasedContactCue).toContain('data-surface-contact="true"');
    expect(diseasedContactCue).toContain('data-process-arrow');
  });

  it('activates surface, epithelium, contact, and immune cues independently', () => {
    expect(CUE_ACTIONS).toEqual(['surface', 'epithelium', 'contact', 'immune']);

    const renderCues = (cues: Partial<Record<(typeof CUE_ACTIONS)[number], number>>) =>
      renderToStaticMarkup(
        <MucosaExposure
          state="diseased"
          severity={1}
          cueProgress={{surface: 0, epithelium: 0, contact: 0, immune: 0, ...cues}}
        />,
      );

    const none = renderCues({});
    expect(none).not.toContain('data-cue-active="surface"');
    expect(none).not.toContain('data-cue-active="epithelium"');
    expect(none).not.toContain('data-surface-contact="true"');
    expect(none).not.toContain('data-process-arrow');
    expect(none).not.toContain('data-immune-active="true"');

    const surfaceOnly = renderCues({surface: 1});
    expect(surfaceOnly).toContain('data-cue-active="surface"');
    expect(surfaceOnly).not.toContain('data-cue-active="epithelium"');
    expect(surfaceOnly).not.toContain('data-surface-contact="true"');
    expect(surfaceOnly).not.toContain('data-immune-active="true"');

    const epitheliumOnly = renderCues({epithelium: 1});
    expect(epitheliumOnly).toContain('data-cue-active="epithelium"');
    expect(epitheliumOnly).not.toContain('data-cue-active="surface"');
    expect(epitheliumOnly).not.toContain('data-surface-contact="true"');
    expect(epitheliumOnly).not.toContain('data-immune-active="true"');

    const contactOnly = renderCues({contact: 1});
    expect(contactOnly).toContain('data-surface-contact="true"');
    expect(contactOnly).toContain('data-process-arrow');
    expect(contactOnly).not.toContain('data-cue-active="surface"');
    expect(contactOnly).not.toContain('data-cue-active="epithelium"');
    expect(contactOnly).not.toContain('data-immune-active="true"');

    const immuneOnly = renderCues({immune: 1});
    expect(immuneOnly).toContain('data-immune-active="true"');
    expect(immuneOnly).not.toContain('data-surface-contact="true"');
    expect(immuneOnly).not.toContain('data-process-arrow');
    expect(immuneOnly).not.toContain('data-cue-active="surface"');
    expect(immuneOnly).not.toContain('data-cue-active="epithelium"');
  });

  it('renders all six anatomical layers in back-to-front order and satisfies flat-craft rules', () => {
    const normal = renderToStaticMarkup(<MucosaExposure state="normal" severity={0} />);
    const diseased = renderToStaticMarkup(<MucosaExposure state="diseased" severity={1} />);

    let previousIndex = -1;
    for (const layer of LAYERS) {
      const marker = `data-layer="${layer}"`;
      expect(normal).toContain(marker);
      expect(diseased).toContain(marker);
      const index = diseased.indexOf(marker);
      expect(index).toBeGreaterThan(previousIndex);
      previousIndex = index;
    }

    expect(normal).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=/i);
    expect(diseased).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=/i);

    const countShapes = (svg: string) =>
      (svg.match(/<(path|rect|circle|ellipse|polygon)\b/g) ?? []).length;
    const uniqueFills = (fragment: string) =>
      new Set(
        (fragment.match(/fill="(#[0-9A-Fa-f]{6})"/g) ?? []).map((m) =>
          m.slice(6, -1).toUpperCase(),
        ),
      );

    expect(countShapes(normal)).toBeGreaterThanOrEqual(45);
    expect(countShapes(diseased)).toBeGreaterThanOrEqual(65);
    expect(uniqueFills(diseased).size).toBeGreaterThanOrEqual(8);

    for (const layer of PRIMARY_LAYERS) {
      const layerRegex = new RegExp(
        `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)(?=<g[^>]*data-layer=|<path[^>]*data-process-arrow|<\\/svg>)`,
      );
      const match = diseased.match(layerRegex);
      expect(match, `missing layer ${layer}`).not.toBeNull();
      expect(uniqueFills(match![0]).size, `${layer} distinct fills`).toBeGreaterThanOrEqual(3);
    }
  });

  it('keeps content box >= 75%, focus regions bounded, and labels non-overlapping with leaders', () => {
    expect(CONTENT_BOX.width / 560).toBeGreaterThanOrEqual(0.75);
    expect(CONTENT_BOX.height / 560).toBeGreaterThanOrEqual(0.75);

    for (const {left, top, width, height} of Object.values(FOCUS_REGIONS)) {
      expect(left).toBeGreaterThanOrEqual(0);
      expect(top).toBeGreaterThanOrEqual(0);
      expect(left + width).toBeLessThanOrEqual(560);
      expect(top + height).toBeLessThanOrEqual(560);
    }

    const labelEntries = Object.entries(LABELS);
    expect(labelEntries.length).toBeLessThanOrEqual(6);
    labelEntries.forEach(([, label], index) => {
      expect(label.region in FOCUS_REGIONS).toBe(true);
      expect(label.x).toBeGreaterThan(0);
      expect(label.y).toBeGreaterThan(0);
      expect(label.x + label.width).toBeLessThan(560);
      expect(label.y + label.height).toBeLessThan(560);
      for (const [, other] of labelEntries.slice(index + 1)) {
        expect(
          label.x + label.width <= other.x ||
            other.x + other.width <= label.x ||
            label.y + label.height <= other.y ||
            other.y + other.height <= label.y,
        ).toBe(true);
      }
    });

    const labeled = renderToStaticMarkup(
      <MucosaExposure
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
  });
});
