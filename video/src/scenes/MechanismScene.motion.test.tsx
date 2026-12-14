import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {mechanismCamera, MechanismScene, type MechanismKind} from './MechanismScene';
import {ArterySection, arteryGeometry} from '../anatomy/ArterySection';
import {Heart} from '../anatomy/Heart';
import type {Scene} from '../types';
import {HealthVideo} from '../HealthVideo';
import {parseRenderInput} from '../types';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', async (original) => ({
  ...await original<typeof import('remotion')>(),
  AbsoluteFill: 'div', Audio: 'audio', Sequence: ({children}: {children: React.ReactNode}) => children, useCurrentFrame: () => clock.frame,
  useVideoConfig: () => ({fps: 30}),
}));
const scene: Scene = {
  id: 'S-MOTION-01', start_frame: 0, duration_frames: 90, narration: '', visual: 'anatomy_animation',
  anatomy: {subject: 'artery_cross_section', state: 'diseased', severity: 0.8, motion: ''},
};
const render = (kind: MechanismKind, frame: number, s = scene) => {
  clock.frame = frame;
  return renderToStaticMarkup(<MechanismScene scene={s} kind={kind} />);
};
const attribute = (markup: string, name: string) => markup.match(new RegExp(`${name}="([^"]+)"`))?.[1];
const camera = (markup: string) => markup.match(/data-mechanism-camera="true" style="([^"]+)"/)?.[1];
const numbers = (markup: string, name: string) => [...markup.matchAll(new RegExp(`${name}="([^"]+)"`, 'g'))].map(m => Number(m[1]));

describe('visible mechanism motion', () => {
  it('avoids colliding arbitrary scene ids for the same subject across visual types and editorial breaks', () => {
    const mechanism = (id: string, start_frame: number) => ({...scene, id, start_frame});
    const input = parseRenderInput({title: 'Framing test', audio_file: 'silence.wav', visual_budget_profile: 'explain_first_v1', scenes: [
      mechanism('alpha', 0), {...mechanism('alphaX', 90), visual: 'process_animation'},
      {id: 'pause', start_frame: 180, duration_frames: 90, narration: 'Pause', visual: 'whiteboard'},
      mechanism('alphaXX', 270), mechanism('alphaXXX', 360), mechanism('alphaXXXX', 450),
    ]});
    clock.frame = 45;
    const output = renderToStaticMarkup(<HealthVideo {...input} />);
    const framings = [...output.matchAll(/data-framing="([^"]+)"/g)].map(match => match[1]);
    expect(framings).toHaveLength(5);
    for (let i = 1; i < framings.length; i++) expect(framings[i]).not.toBe(framings[i - 1]);
    expect(renderToStaticMarkup(<HealthVideo {...input} />)).toBe(output);
  });
  it('offers four deterministic framings and never repeats adjacent numeric scene ids', () => {
    const names = new Set<string>();
    for (let id = 1; id <= 100; id++) {
      const first = mechanismCamera(`S-${id}`, 0);
      const last = mechanismCamera(`S-${id}`, 1);
      names.add(first.framing);
      expect(first.framing).not.toBe(mechanismCamera(`S-${id + 1}`, 0).framing);
      expect(first.zoom).toBeGreaterThanOrEqual(1);
      expect(last.zoom).toBeLessThanOrEqual(1.5);
      expect(last).toEqual(mechanismCamera(`S-${id}`, 1));
      expect(last.zoom).toBeGreaterThan(first.zoom);
    }
    expect([...names].sort()).toEqual(['center', 'left', 'right', 'wide']);
  });
  for (const kind of ['anatomy', 'process', 'comparison', 'timelapse'] as const) {
    for (const subject of ['artery_cross_section', 'heart'] as const) {
      it(`${kind}/${subject} holds the legacy camera still and keeps organ geometry free of loops through first/mid/last frames`, () => {
        const outputs = [0, 45, 89].map(frame => render(kind, frame, {...scene, anatomy: {...scene.anatomy!, subject}}));
        const cameras = outputs.map(camera);
        expect(cameras.every(Boolean)).toBe(true);
        // FX2 (bác sĩ 2026-12-12, 1a): no scene-long slow zoom/pan on beat-less mechanism scenes.
        expect(new Set(cameras).size).toBe(1);
        const geometry = outputs.map(output => subject === 'heart'
          ? attribute(output, 'data-beat-scale') : attribute(output, 'data-lumen-radius'));
        // FX2 (bác sĩ 2026-12-12, 1a): tim không còn nhịp đập; lòng mạch chỉ đổi theo mức bệnh, không theo nhịp.
        if (subject === 'heart') expect([...new Set(geometry)]).toEqual(['1']);
        expect(render(kind, 45, {...scene, anatomy: {...scene.anatomy!, subject}})).toBe(outputs[1]);
      });
    }
  }
  it('varies deterministic camera drift with scene id', () => {
    expect(camera(render('process', 45))).not.toBe(camera(render('process', 45, {...scene, id: 'S-MOTION-02'})));
  });
  it('progresses diseased anatomy from 40% and comparison/timelapse from zero to target', () => {
    for (const kind of ['anatomy', 'comparison', 'timelapse'] as const) {
      const expectedStart = kind === 'anatomy' ? 0.32 : 0;
      const diseased = [0, 45, 89].map(frame => numbers(render(kind, frame), 'data-severity').at(-1)!);
      expect(diseased[0]).toBeCloseTo(expectedStart);
      expect(diseased[1]).toBeGreaterThan(diseased[0]);
      expect(diseased[1]).toBeLessThan(diseased[2]);
      expect(diseased[2]).toBeCloseTo(0.8);
    }
    for (const frame of [0, 45, 89]) {
      expect(numbers(render('comparison', frame), 'data-severity')[0]).toBe(0);
      const normal = render('anatomy', frame, {...scene, anatomy: {...scene.anatomy!, state: 'normal'}});
      expect(numbers(normal, 'data-severity')).toEqual([0]);
    }
  });
  it('keeps the artery wall still with no pulse (FX2 1a)', () => {
    const radii = Array.from({length: 30}, (_, frame) => arteryGeometry('diseased', 1, frame, 30).outerRadius);
    expect(Math.max(...radii) - Math.min(...radii)).toBe(0);
  });
  for (const Organ of [ArterySection, Heart]) {
    it(`${Organ.name} shows a still process arrow and still flow cells (FX2 1a: no beat, no loop)`, () => {
      const organ = (frame: number, emphasizeFlow: boolean) => {
        clock.frame = frame;
        return renderToStaticMarkup(<Organ state="diseased" severity={0.8} emphasizeFlow={emphasizeFlow} />);
      };
      const outputs = [0, 5, 89].map(frame => organ(frame, true));
      const arrows = outputs.map(output => output.match(/data-flow-arrow="true" transform="([^"]+)"/)?.[1]);
      expect(arrows.every(Boolean)).toBe(true);
      expect(new Set(arrows).size).toBe(1);
      expect(new Set(outputs).size).toBe(1);
      expect(organ(0, false)).toBe(organ(89, false));
    });
  }
});
