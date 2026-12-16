import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import type {DiagramLabel} from './annotations';
import {
  CUE_ACTIONS,
  IntestinalVitaminCAbsorption,
  LABELS,
  PARTICLES,
  VILLUS_CENTERS,
} from './IntestinalVitaminCAbsorption';

const MAX_PARTICLE_RADIUS = 8; // r = 6 + disease * 2, disease <= 1
const LEADER_CLEARANCE = MAX_PARTICLE_RADIUS + 4;

const leaderSegment = (label: DiagramLabel): readonly [number, number, number, number] => {
  const {x, y, width, height, anchor} = label;
  const startX = Math.max(x, Math.min(x + width, anchor[0]));
  const startY = anchor[1] < y ? y : anchor[1] > y + height ? y + height : y + height / 2;
  return [startX, startY, anchor[0], anchor[1]];
};

const pointToSegmentDistance = (
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): number => {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const lenSq = dx * dx + dy * dy;
  if (lenSq === 0) return Math.hypot(px - x1, py - y1);
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq));
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
};

describe('IntestinalVitaminCAbsorption', () => {
  it('places cells anchor on a villus epithelial wall, not in the inter-villus gap', () => {
    const [ax, ay] = LABELS.cells.anchor;
    expect(ay).toBeGreaterThanOrEqual(235);
    expect(ay).toBeLessThanOrEqual(340);

    const onEpithelialWall = VILLUS_CENTERS.some((center) => {
      const dx = Math.abs(ax - center);
      return dx >= 10 && dx <= 22;
    });
    expect(onEpithelialWall).toBe(true);
  });

  it('places lumen anchor in open lumen space above villi tips and outside every particle', () => {
    const [ax, ay] = LABELS.lumen.anchor;
    expect(ay).toBeGreaterThan(110);
    expect(ay).toBeLessThan(195);

    for (const p of PARTICLES) {
      const dist = Math.hypot(ax - p.cx, ay - p.cy);
      expect(dist, `lumen anchor overlaps particle (${p.cx}, ${p.cy})`).toBeGreaterThan(MAX_PARTICLE_RADIUS);
    }
  });

  it('keeps lumen and cells leader lines clear of all particles and keeps label boxes non-overlapping', () => {
    for (const key of ['lumen', 'cells'] as const) {
      const [x1, y1, x2, y2] = leaderSegment(LABELS[key]);
      for (const p of PARTICLES) {
        const dist = pointToSegmentDistance(p.cx, p.cy, x1, y1, x2, y2);
        expect(
          dist,
          `leader for ${key} passes too close to particle (${p.cx}, ${p.cy})`,
        ).toBeGreaterThan(LEADER_CLEARANCE);
      }
    }

    const entries = Object.entries(LABELS);
    entries.forEach(([id, a], idx) => {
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
  });

  it('shows absorption arrow only when cueProgress.absorb > 0 and fades it in progressively', () => {
    expect(CUE_ACTIONS).toEqual(['flow', 'absorb', 'retain']);

    const noCue = renderToStaticMarkup(
      <IntestinalVitaminCAbsorption state="normal" severity={0} />,
    );
    expect(noCue).not.toContain('data-process-arrow');
    expect(noCue).not.toContain('data-absorb-dot');

    const flowOnly = renderToStaticMarkup(
      <IntestinalVitaminCAbsorption state="normal" severity={0} cueProgress={{flow: 1}} />,
    );
    expect(flowOnly).not.toContain('data-process-arrow');
    expect(flowOnly).not.toContain('data-absorb-dot');

    const absorbZero = renderToStaticMarkup(
      <IntestinalVitaminCAbsorption state="normal" severity={0} cueProgress={{absorb: 0}} />,
    );
    expect(absorbZero).not.toContain('data-process-arrow');
    expect(absorbZero).not.toContain('data-absorb-dot');

    const absorbHalf = renderToStaticMarkup(
      <IntestinalVitaminCAbsorption state="normal" severity={0} cueProgress={{absorb: 0.5}} />,
    );
    expect(absorbHalf).toContain('data-process-arrow');
    expect(absorbHalf).toContain('data-absorb-dot');
    const halfOpacityMatch = absorbHalf.match(/data-cue="absorb"[^>]*opacity="([^"]+)"/);
    expect(halfOpacityMatch).not.toBeNull();
    const halfOpacity = Number(halfOpacityMatch?.[1]);
    expect(halfOpacity).toBeGreaterThan(0);
    expect(halfOpacity).toBeLessThan(1);

    const absorbFull = renderToStaticMarkup(
      <IntestinalVitaminCAbsorption state="normal" severity={0} cueProgress={{absorb: 1}} />,
    );
    expect(absorbFull).toContain('data-process-arrow');
    expect(absorbFull).toContain('data-absorb-dot');
    const fullOpacityMatch = absorbFull.match(/data-cue="absorb"[^>]*opacity="([^"]+)"/);
    expect(fullOpacityMatch).not.toBeNull();
    expect(Number(fullOpacityMatch?.[1])).toBe(1);
  });

  it('produces identical markup across repeated renders with the same props', () => {
    const props = {
      state: 'diseased' as const,
      severity: 0.6,
      cueProgress: {absorb: 1},
      visibleLabels: ['lumen', 'cells', 'blood'],
    };
    const first = renderToStaticMarkup(<IntestinalVitaminCAbsorption {...props} />);
    const second = renderToStaticMarkup(<IntestinalVitaminCAbsorption {...props} />);
    expect(second).toBe(first);
  });
});
