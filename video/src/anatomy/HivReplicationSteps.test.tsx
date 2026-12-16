import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  CONTENT_BOX,
  CUE_ACTIONS,
  FOCUS_REGIONS,
  HivReplicationSteps,
  LABELS,
} from './HivReplicationSteps';

const clock = vi.hoisted(() => ({frame: 180}));
vi.mock('remotion', () => ({
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const EXPECTED_LAYERS = [
  'sample-window',
  'host-cell-membrane',
  'host-nucleus',
  'hiv-binding',
  'viral-entry',
  'reverse-transcription',
  'dna-integration',
  'viral-budding',
] as const;

describe('HivReplicationSteps', () => {
  it('shows intact host cell and host DNA in normal state with no active replication steps', () => {
    const normal = renderToStaticMarkup(
      <HivReplicationSteps state="normal" severity={1} cueProgress={{bind: 1, bud: 1}} />,
    );
    expect(normal).toContain('viewBox="0 0 560 560"');
    expect(normal).toContain('data-state="normal"');
    expect(normal).toContain('data-layer="host-cell-membrane"');
    expect(normal).toContain('data-layer="host-nucleus"');
    expect(normal).not.toMatch(/data-step="(bind|enter|reverse_transcribe|integrate|bud)"/);
    expect(normal).not.toContain('data-process-arrow');
  });

  it('activates each of the five CUE_ACTIONS independently via cueProgress', () => {
    expect(CUE_ACTIONS).toEqual([
      'bind',
      'enter',
      'reverse_transcribe',
      'integrate',
      'bud',
    ]);

    for (const activeAction of CUE_ACTIONS) {
      const cueProgress = Object.fromEntries(
        CUE_ACTIONS.map((action) => [action, action === activeAction ? 1 : 0]),
      );
      const html = renderToStaticMarkup(
        <HivReplicationSteps state="diseased" severity={1} cueProgress={cueProgress} />,
      );
      expect(html).toContain(`data-step="${activeAction}"`);
      for (const otherAction of CUE_ACTIONS) {
        if (otherAction !== activeAction) {
          expect(html).not.toContain(`data-step="${otherAction}"`);
        }
      }
    }
  });

  it('renders all 8 data-layer attributes and deterministic frame seeking in diseased state', () => {
    clock.frame = 0;
    const atStart = renderToStaticMarkup(<HivReplicationSteps state="diseased" severity={1} />);
    clock.frame = 120;
    const mid = renderToStaticMarkup(<HivReplicationSteps state="diseased" severity={1} />);
    clock.frame = 180;
    const atEnd = renderToStaticMarkup(<HivReplicationSteps state="diseased" severity={1} />);
    clock.frame = 0;
    expect(renderToStaticMarkup(<HivReplicationSteps state="diseased" severity={1} />)).toBe(atStart);
    expect(mid).not.toBe(atStart);

    for (const layer of EXPECTED_LAYERS) {
      expect(atEnd).toContain(`data-layer="${layer}"`);
    }
    for (const action of CUE_ACTIONS) {
      expect(atEnd).toContain(`data-step="${action}"`);
    }
  });

  it('enforces flat-craft rules, shape density, and multi-tone layers', () => {
    clock.frame = 180;
    const normal = renderToStaticMarkup(<HivReplicationSteps state="normal" severity={0} />);
    const diseased = renderToStaticMarkup(<HivReplicationSteps state="diseased" severity={1} />);

    const countShapes = (svg: string) =>
      (svg.match(/<(path|rect|circle|ellipse|polygon)\b/g) ?? []).length;
    const uniqueFills = (fragment: string) =>
      new Set(
        (fragment.match(/fill="(#[0-9A-Fa-f]{6})"/g) ?? []).map((m) =>
          m.slice(6, -1).toUpperCase(),
        ),
      );

    expect(normal).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=/i);
    expect(diseased).not.toMatch(/<(linearGradient|radialGradient|filter)\b|filter=/i);
    expect(normal).not.toMatch(/rgb\(|rgba\(/i);
    expect(diseased).not.toMatch(/rgb\(|rgba\(/i);

    expect(countShapes(normal)).toBeGreaterThanOrEqual(45);
    expect(countShapes(diseased)).toBeGreaterThanOrEqual(65);
    expect(uniqueFills(diseased).size).toBeGreaterThanOrEqual(8);

    for (const layer of [
      'sample-window',
      'host-cell-membrane',
      'host-nucleus',
      'hiv-binding',
      'viral-budding',
    ] as const) {
      const layerRegex = new RegExp(
        `<g[^>]*data-layer="${layer}"[^>]*>([\\s\\S]*?)(?=<g[^>]*data-layer=|<path[^>]*data-process-arrow|<\\/svg>)`,
      );
      const match = diseased.match(layerRegex);
      expect(match, `missing layer ${layer}`).not.toBeNull();
      expect(uniqueFills(match![0]).size).toBeGreaterThanOrEqual(3);
    }
  });

  it('keeps CONTENT_BOX >= 75% of 560, FOCUS_REGIONS bounded, and LABELS non-overlapping and renderable', () => {
    expect(CONTENT_BOX.left).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.top).toBeGreaterThanOrEqual(0);
    expect(CONTENT_BOX.left + CONTENT_BOX.width).toBeLessThanOrEqual(560);
    expect(CONTENT_BOX.top + CONTENT_BOX.height).toBeLessThanOrEqual(560);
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
    labelEntries.forEach(([id, label], index) => {
      expect(label.region in FOCUS_REGIONS, `${id} region`).toBe(true);
      expect(label.x).toBeGreaterThanOrEqual(0);
      expect(label.y).toBeGreaterThanOrEqual(0);
      expect(label.x + label.width).toBeLessThanOrEqual(560);
      expect(label.y + label.height).toBeLessThanOrEqual(560);
      for (const [, other] of labelEntries.slice(index + 1)) {
        const overlaps =
          label.x < other.x + other.width &&
          label.x + label.width > other.x &&
          label.y < other.y + other.height &&
          label.y + label.height > other.y;
        expect(overlaps).toBe(false);
      }
    });

    const labeled = renderToStaticMarkup(
      <HivReplicationSteps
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

  // FX.25: HIV rev 001 real regression cases S45 & S36
  it('draws target graphics for requested labels in HIV S45 and S36 without revealing unrequested steps', () => {
    // S45 (frame 6934): only reverse_transcribe cue active (0.8), all 5 labels visible
    const s45 = renderToStaticMarkup(
      <HivReplicationSteps
        state="diseased"
        severity={0.4}
        cueProgress={{bind: 0, enter: 0, reverse_transcribe: 0.8, integrate: 0, bud: 0}}
        visibleLabels={['hiv', 'viral_rna', 'viral_dna', 'host_dna', 'new_virus']}
      />,
    );
    for (const id of ['hiv', 'viral_rna', 'viral_dna', 'host_dna', 'new_virus'] as const) {
      expect(s45, `S45 missing target for ${id}`).toContain(`data-label-target="${id}"`);
      expect(s45, `S45 missing label for ${id}`).toContain(`data-label="${id}"`);
    }
    expect(s45).toContain('data-step="bind"');
    expect(s45).toContain('data-step="enter"');
    expect(s45).toContain('data-step="reverse_transcribe"');
    expect(s45).toContain('data-step="bud"');
    // integrate was neither cued nor requested by any visible label -> stays hidden
    expect(s45).not.toContain('data-step="integrate"');

    // S45 without any cues (cueProgress=undefined) still draws every requested label target
    const s45NoCue = renderToStaticMarkup(
      <HivReplicationSteps
        state="diseased"
        severity={0.4}
        visibleLabels={['hiv', 'viral_rna', 'viral_dna', 'host_dna', 'new_virus']}
      />,
    );
    for (const id of ['hiv', 'viral_rna', 'viral_dna', 'host_dna', 'new_virus'] as const) {
      expect(s45NoCue).toContain(`data-label-target="${id}"`);
    }

    // S36 (frame 5355): bind cue active (0.7), labels ['hiv', 'viral_rna', 'viral_dna'] visible
    const s36 = renderToStaticMarkup(
      <HivReplicationSteps
        state="diseased"
        severity={0.45}
        cueProgress={{bind: 0.7, enter: 0, reverse_transcribe: 0, integrate: 0, bud: 0}}
        visibleLabels={['hiv', 'viral_rna', 'viral_dna']}
      />,
    );
    for (const id of ['hiv', 'viral_rna', 'viral_dna'] as const) {
      expect(s36, `S36 missing target for ${id}`).toContain(`data-label-target="${id}"`);
      expect(s36, `S36 missing label for ${id}`).toContain(`data-label="${id}"`);
    }
    expect(s36).toContain('data-step="bind"');
    expect(s36).toContain('data-step="enter"');
    expect(s36).toContain('data-step="reverse_transcribe"');
    expect(s36).not.toContain('data-step="integrate"');
    expect(s36).not.toContain('data-step="bud"');
  });
});
