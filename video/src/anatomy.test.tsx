import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {ArterySection, arteryGeometry} from './anatomy/ArterySection';
import {Heart, heartGeometry} from './anatomy/Heart';
import {AnatomyScene} from './scenes/AnatomyScene';
import {ProcessScene} from './scenes/ProcessScene';
import {ComparisonScene} from './scenes/ComparisonScene';
import {TimelapseScene} from './scenes/TimelapseScene';
import {brand} from './anatomy/palette';
import {HealthVideo} from './HealthVideo';
import {LAYOUTS, LayoutContext} from './layout';
import {parseRenderInput, type Scene} from './types';
import {ANATOMY_COMPONENTS, ANATOMY_CONTENT_BOXES} from './anatomy/registry';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', async (original) => ({
  ...await original<typeof import('remotion')>(),
  AbsoluteFill: 'div', Sequence: 'section', Audio: 'audio', Img: 'img',
  staticFile: (path: string) => `/static/${path}`,
  useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));

const scene: Scene = {
  id: 'S-TEST-01', start_frame: 0, duration_frames: 90,
  narration: 'Illustration only — never displayed', visual: 'anatomy_animation',
  anatomy: {subject: 'artery_cross_section', state: 'diseased', severity: 0.8, motion: 'Illustration only'},
  visual_assets: [{path: 'assets/explain.svg', role: 'mascot', pose: 'explain'}],
};
const html = (Component: React.FC<{scene: Scene}>, s = scene, format: keyof typeof LAYOUTS = 'youtube_long') =>
  renderToStaticMarkup(<LayoutContext.Provider value={LAYOUTS[format]}><Component scene={s} /></LayoutContext.Provider>);

describe('anatomy geometry', () => {
  it('every registered subject fills at least 75% of its square viewBox in both dimensions', () => {
    for (const [subject, Organ] of Object.entries(ANATOMY_COMPONENTS)) {
      const output = renderToStaticMarkup(<Organ state="diseased" severity={1} emphasizeFlow />);
      const [x, y, width, height] = output.match(/viewBox="([^"]+)"/)![1].split(' ').map(Number);
      const content = ANATOMY_CONTENT_BOXES[subject as keyof typeof ANATOMY_CONTENT_BOXES];
      expect(width).toBe(height);
      expect(content.width / width, subject).toBeGreaterThanOrEqual(.75);
      expect(content.height / height, subject).toBeGreaterThanOrEqual(.75);
      expect(content.left).toBeGreaterThanOrEqual(x);
      expect(content.top).toBeGreaterThanOrEqual(y);
      expect(content.left + content.width).toBeLessThanOrEqual(x + width);
      expect(content.top + content.height).toBeLessThanOrEqual(y + height);
    }
  });
  it('thickens the wall and narrows the lumen monotonically, preserving normal geometry', () => {
    const normal = arteryGeometry('normal', 0, 0, 30);
    const mild = arteryGeometry('diseased', 0.4, 0, 30);
    const severe = arteryGeometry('diseased', 0.9, 0, 30);
    expect(normal.wallThickness).toBeLessThan(mild.wallThickness);
    expect(mild.wallThickness).toBeLessThan(severe.wallThickness);
    expect(normal.lumenRadius).toBeGreaterThan(mild.lumenRadius);
    expect(mild.lumenRadius).toBeGreaterThan(severe.lumenRadius);
    expect(arteryGeometry('normal', 1, 0, 30)).toEqual(normal);
    expect(severe.flowSpeed).toBeLessThan(normal.flowSpeed);
    expect(severe.cellCount).toBeGreaterThan(normal.cellCount);
  });
  it('keeps artery and heart still across frames (FX2 1a) and thickens the left ventricle', () => {
    expect(arteryGeometry('normal', 0, 5, 30).outerRadius).toBe(arteryGeometry('normal', 0, 0, 30).outerRadius);
    expect(heartGeometry('diseased', 1, 0, 30).wallThickness).toBeGreaterThan(heartGeometry('normal', 0, 0, 30).wallThickness);
    for (const Component of [ArterySection, Heart]) {
      clock.frame = 0;
      const first = renderToStaticMarkup(<Component state="diseased" severity={0.8} />);
      clock.frame = 5;
      expect(renderToStaticMarkup(<Component state="diseased" severity={0.8} />)).toBe(first);
    }
  });
});

describe('mechanism scenes', () => {
  it('never draws the internal source marker', () => {
    const output = html(AnatomyScene, {...scene, source_marker: '[12]'});
    expect(output).not.toContain('[12]');
  });
  it('places readable captions after the closed subject camera in 9:16 and omits caption band in 16:9', () => {
    clock.frame = 0;
    const portrait = html(AnatomyScene, {...scene, narration: 'Caption words', visual_assets: []}, 'vertical_clip');
    expect(portrait).toContain('data-mechanism-caption-band="true"');
    expect(portrait).toContain('background-color:#FFFDF7');
    expect(portrait).toContain('Caption');
    const end = portrait.indexOf('data-mechanism-caption-band');
    expect(portrait.slice(0, end)).toContain('</div>');

    const landscape = html(AnatomyScene, {...scene, narration: 'Caption words', visual_assets: []}, 'youtube_long');
    expect(landscape).not.toContain('data-mechanism-caption-band');
    expect(landscape).not.toContain('aria-label="Phụ đề đang đọc"');
    expect(landscape).not.toContain('Caption');
  });
  for (const Component of [AnatomyScene, ProcessScene, ComparisonScene, TimelapseScene]) {
    for (const format of ['youtube_long', 'vertical_clip'] as const) {
      for (const subject of ['artery_cross_section', 'heart'] as const) {
        it(`${Component.name} renders ${subject} in ${format} at first/mid/last frames`, () => {
          for (const frame of [0, 45, 89]) {
            clock.frame = frame;
            const output = html(Component, {...scene, anatomy: {...scene.anatomy!, subject}}, format);
            expect(output).toContain('<svg');
            expect(output).toContain('background-color:#F7F4EC');
            expect(output).toContain('data-mascot-presenter="true"');
            expect(output).not.toContain('data-mascot-plate');
            expect(output).toContain('/static/assets/explain.svg');
            if (format === 'vertical_clip') {
              expect(output).toContain('data-mechanism-caption-band="true"');
              expect(output).toContain('Illustration');
            } else {
              expect(output).not.toContain('data-mechanism-caption-band');
              expect(output).not.toContain('aria-label="Phụ đề đang đọc"');
            }
            expect(output).not.toMatch(/NaN|Infinity|linearGradient|radialGradient|filter=|animation:/);
            expect(html(Component, {...scene, anatomy: {...scene.anatomy!, subject}}, format)).toBe(output);
          }
        });
      }
    }
    it(`${Component.name} rejects unknown subjects and missing anatomy`, () => {
      expect(() => html(Component, {...scene, anatomy: {...scene.anatomy!, subject: 'unknown' as never}})).toThrow(/Unsupported anatomy subject: unknown/);
      expect(() => html(Component, {...scene, anatomy: undefined})).toThrow(/requires anatomy/);
    });
  }
  it('switches comparison axis and forces normal/diseased states', () => {
    expect(html(ComparisonScene)).toContain('flex-direction:row');
    expect(html(ComparisonScene, scene, 'vertical_clip')).toContain('flex-direction:column');
    expect(html(ComparisonScene)).toContain('data-state="normal"');
    expect(html(ComparisonScene)).toContain('data-state="diseased"');
  });
  it('animates timelapse severity from zero to the target', () => {
    clock.frame = 0;
    expect(html(TimelapseScene)).toContain('data-severity="0"');
    clock.frame = 89;
    expect(html(TimelapseScene)).toContain('data-severity="0.8"');
  });
  it('clips camera detail to a viewport before rendering the stationary presenter', () => {
    const output = html(AnatomyScene);
    expect(output).toContain('data-mechanism-subject-region="true"');
    expect(output).toContain('overflow:hidden');
    expect(output.indexOf('data-mascot-presenter')).toBeGreaterThan(output.indexOf('data-mechanism-camera'));
    expect(output).toMatch(/<\/svg><\/div><\/div><\/div><div data-mascot-presenter/);
  });
  it.each(['anatomy_animation', 'process_animation', 'comparison', 'timelapse'] as const)('dispatches %s without duplicate mascots', (visual) => {
    const props = parseRenderInput({title: 'Illustration only', audio_file: 'audio/silence.wav', visual_budget_profile: 'explain_first_v1', scenes: [{...scene, visual}]});
    const output = renderToStaticMarkup(<HealthVideo {...props} />);
    expect(output).toContain('<svg');
    expect(output.match(/src="\/static\/assets\/explain.svg"/g)).toHaveLength(1);
  });
});


describe('visual regression fixes', () => {
  it('keeps a clear heart silhouette with rounded great vessels and no white chamber marks', () => {
    const output = renderToStaticMarkup(<Heart state="normal" severity={0} />);
    expect(output).not.toContain(brand.off_white);
    expect(output).not.toContain('M202 271 L231 286');
    expect(output).toContain('data-vessel="aortic-arch"');
    expect(output).toContain('data-vessel="pulmonary-trunk"');
    expect(output).toContain('viewBox="80 10 520 520"');
  });
  it('keeps organs opposite the presenter without overlapping its window', () => {
    for (const layout of Object.values(LAYOUTS)) {
      const l = layout.mechanism;
      for (const box of [l.subject, ...l.comparison]) {
        if (layout.frame.height > layout.frame.width) {
          expect(box.top + box.height).toBeLessThanOrEqual(l.mascot.top);
          expect(box.left + box.width / 2).toBeGreaterThan(l.mascot.left + l.mascot.width / 2);
        } else {
          expect(box.left).toBeGreaterThanOrEqual(l.mascot.left + l.mascot.width);
        }
      }
    }
  });
  it.each([AnatomyScene, ProcessScene, ComparisonScene, TimelapseScene])('%s selects the background by mascot presence, not by other assets', (Component) => {
    expect(html(Component)).toContain(`background-color:${brand.off_white};color:${brand.navy}`);
    for (const visual_assets of [[], [{path: 'brand.svg', role: 'brand' as const}]]) {
      const output = html(Component, {...scene, visual_assets});
      expect(output).toContain(`background-color:${brand.night};color:${brand.off_white}`);
      expect(output).not.toContain('data-mascot-presenter');
    }
  });
  it('gives the process arrow contrast on both backgrounds', () => {
    expect(html(ProcessScene)).toContain(`stroke="${brand.navy}"`);
    expect(html(ProcessScene, {...scene, visual_assets: []})).toContain(`stroke="${brand.yellow}"`);
  });
});


describe('anterior heart regression', () => {
  it('places the apex right of the base and the aortic arch above and to its left', () => {
    const g = heartGeometry('normal', 0, 0, 30);
    expect(g.apex.x).toBeGreaterThan(g.base.x);
    expect(g.apex.y).toBeGreaterThan(g.base.y);
    expect(g.aortaArchApex.y).toBeLessThan(g.base.y);
    expect(g.aortaArchApex.x).toBeLessThan(g.base.x);
    const output = renderToStaticMarkup(<Heart state="normal" severity={0} />);
    expect(output).toContain(`${g.apex.x} ${g.apex.y}`);
    expect(output).toContain('data-vessel="superior-vena-cava"');
    expect(output).toContain('data-vessel="aortic-branches"');
    expect(output).toContain('data-septum="true"');
    expect(output).not.toMatch(/stroke=|gradient|filter=/i);
  });
  it('insets the LV cavity monotonically with severity and preserves normal geometry', () => {
    const stages = [0, 0.25, 0.5, 0.75, 1].map(s => heartGeometry('diseased', s, 0, 30));
    for (let i = 1; i < stages.length; i++) {
      expect(stages[i].wallThickness).toBeGreaterThan(stages[i - 1].wallThickness);
      const coords = (path: string) => path.match(/[-\d.]+/g)!.map(Number);
      const previous = coords(stages[i - 1].leftVentricleCavity);
      const current = coords(stages[i].leftVentricleCavity);
      expect(current[0]).toBeGreaterThan(previous[0]);
      expect(current[4]).toBeLessThan(previous[4]);
      expect(current[7]).toBeLessThan(previous[7]);
    }
    expect(heartGeometry('normal', 1, 0, 30)).toEqual(heartGeometry('normal', 0, 0, 30));
    const surface = renderToStaticMarkup(<Heart state="normal" severity={0} cutaway={false} />);
    expect(surface).toContain('data-heart-silhouette="true"');
    expect(surface).not.toContain('data-cutaway-chambers');
  });
  it('holds the heart at rest without beating (FX2 1a) and keeps the apex anchor', () => {
    const early = heartGeometry('normal', 0, 0, 30);
    const later = heartGeometry('normal', 0, 6, 30);
    expect(later).toEqual(early);
    expect(early.scaleX).toBe(1);
    expect(early.scaleY).toBe(1);
    expect(early.atrialScale).toBe(1);
    clock.frame = 6;
    expect(renderToStaticMarkup(<Heart state="normal" severity={0} />)).toContain('translate(365 510) scale(');
  });
});
