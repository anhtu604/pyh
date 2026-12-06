import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import library from './library.json';
import {ANATOMY_COMPONENTS, ANATOMY_REGISTRY, ANATOMY_VIEW_BOXES} from './registry';
import {CONTENT_BOX, CUE_ACTIONS, FOCUS_REGIONS, LABELS, SkinBarrierCrossSection} from './SkinBarrierCrossSection';

describe('SkinBarrierCrossSection', () => {
  it('shows a surface drop on intact skin and a separate needle path only in the puncture state', () => {
    const intact = renderToStaticMarkup(
      <SkinBarrierCrossSection state="normal" severity={1} cueProgress={{penetrate: 1}}
        visibleLabels={['surface', 'needle']} />,
    );
    const puncture = renderToStaticMarkup(
      <SkinBarrierCrossSection state="diseased" severity={0.75} visibleLabels={Object.keys(LABELS)} />,
    );
    expect(intact).toContain('data-layer="surface-drop"');
    expect(intact).toContain('Bề mặt da');
    expect(intact).not.toMatch(/needle-path|Đầu kim|data-process-arrow/);
    expect(puncture).toContain('Bề mặt da');
    expect(puncture).toContain('data-process-arrow');
    expect(puncture).toContain('data-leader="needle"');
    for (const layer of library.components.skin_barrier_cross_section.layers) {
      expect(puncture).toContain(`data-layer="${layer}"`);
    }
  });

  it('registers the tissue view and keeps labels and focus regions within it', () => {
    const subject = 'skin_barrier_cross_section';
    expect(ANATOMY_COMPONENTS[subject]).toBe(SkinBarrierCrossSection);
    expect(ANATOMY_REGISTRY[subject].scaleLevel).toBe('tissue');
    const {width, height} = ANATOMY_VIEW_BOXES[subject];
    expect(CONTENT_BOX.width).toBeGreaterThanOrEqual(420);
    expect(CONTENT_BOX.height).toBeGreaterThanOrEqual(420);
    expect(CUE_ACTIONS).toEqual(['surface', 'epidermis', 'dermis', 'penetrate']);
    for (const {left, top, width: w, height: h} of Object.values(FOCUS_REGIONS)) {
      expect(left).toBeGreaterThanOrEqual(0);
      expect(top).toBeGreaterThanOrEqual(0);
      expect(left + w).toBeLessThanOrEqual(width);
      expect(top + h).toBeLessThanOrEqual(height);
    }
    const labels = Object.values(LABELS);
    expect(labels.length).toBeLessThanOrEqual(6);
    labels.forEach(({region, x, y, width: w, height: h}, index) => {
      expect(region in FOCUS_REGIONS).toBe(true);
      expect(x).toBeGreaterThan(0);
      expect(y).toBeGreaterThan(0);
      expect(x + w).toBeLessThan(width);
      expect(y + h).toBeLessThan(height);
      for (const other of labels.slice(index + 1)) {
        expect(x + w <= other.x || other.x + other.width <= x
          || y + h <= other.y || other.y + other.height <= y).toBe(true);
      }
    });
  });
});
