import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';

// FX2 (bác sĩ 2026-12-12, 1a): mỗi thành phần hiện đúng lúc rồi ĐỨNG YÊN — không drift, không loop,
// không nhịp đập/xoay/trôi/nhấp nháy. Test này render cùng một hình ở hai khung cách nhau 60 frame (2 s)
// SAU khi hiệu ứng vào đã xong và đòi markup giống hệt nhau.

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', async (original) => {
  const actual = await original<typeof import('remotion')>();
  const R = await import('react');
  const Offset = R.createContext(0);
  const useCurrentFrame = () => clock.frame - R.useContext(Offset);
  const Sequence = ({from = 0, durationInFrames = Infinity, children}: {from?: number; durationInFrames?: number; children: React.ReactNode}) => {
    const parent = R.useContext(Offset);
    const local = clock.frame - parent;
    if (local < from || local >= from + durationInFrames) return null;
    return R.createElement(Offset.Provider, {value: parent + from}, children);
  };
  return {
    ...actual,
    useCurrentFrame,
    Sequence,
    useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 3000}),
    AbsoluteFill: ({children, style, ...rest}: {children?: React.ReactNode; style?: React.CSSProperties}) =>
      R.createElement('div', {...rest, style: {position: 'absolute', inset: 0, ...style}}, children),
    Img: (props: Record<string, unknown>) => R.createElement('img', props),
    staticFile: (p: string) => `/static/${p}`,
  };
});

const {ANATOMY_COMPONENTS, ANATOMY_CUE_ACTIONS, R5_MECHANISM_COMPONENTS} = await import('./registry');
const {MembraneMolecularCloseup} = await import('../scalezoom/MembraneMolecularCloseup');
const {ScientificHepaticArtwork, SCIENTIFIC_HEPATIC_SUBJECTS} = await import('../medanim/ScientificHepaticArtwork');
const {MedAnimAlveolarGasExchange} = await import('../medanim/MedAnimAlveolarGasExchange');
const {MedAnimMacrophagePhagocytosis} = await import('../medanim/MedAnimMacrophagePhagocytosis');
const {MedAnimAtheroscleroticPlaqueRupture} = await import('../medanim/MedAnimAtheroscleroticPlaqueRupture');
const {MedAnimLiverEnzymeLeak} = await import('../medanim/MedAnimLiverEnzymeLeak');

const AFTER_REVEAL = 600;
const TWO_SECONDS_LATER = AFTER_REVEAL + 60;

const at = (frame: number, node: React.ReactElement): string => {
  clock.frame = frame;
  return renderToStaticMarkup(node);
};

const expectStill = (node: React.ReactElement, from = AFTER_REVEAL, to = TWO_SECONDS_LATER) => {
  const first = at(from, node);
  const later = at(to, node);
  expect(later).toBe(first);
};

const fullCues = (actions: readonly string[]): Record<string, number> =>
  Object.fromEntries(actions.map((action) => [action, 1]));

describe('FX2 1a: hình đứng yên sau khi hiện xong', () => {
  it.each(Object.keys(ANATOMY_COMPONENTS))('anatomy %s: frame 600 và 660 giống hệt nhau', (subject) => {
    const Component = ANATOMY_COMPONENTS[subject as keyof typeof ANATOMY_COMPONENTS];
    const cues = fullCues(ANATOMY_CUE_ACTIONS[subject as keyof typeof ANATOMY_CUE_ACTIONS] ?? []);
    expectStill(<Component state="normal" severity={0} />);
    expectStill(<Component state="diseased" severity={1} />);
    expectStill(<Component state="diseased" severity={1} cueProgress={cues} />);
    expectStill(<Component state="diseased" severity={0.8} emphasizeFlow cueProgress={cues} />);
  });

  it.each(Object.keys(R5_MECHANISM_COMPONENTS))('R5 mechanism %s: frame 600 và 660 giống hệt nhau', (id) => {
    const Component = R5_MECHANISM_COMPONENTS[id as keyof typeof R5_MECHANISM_COMPONENTS];
    expectStill(<Component state="diseased" severity={0.7} />);
    expectStill(<Component state="diseased" severity={0.7} cueProgress={{withdraw: 1, inflammation: 1, waste: 1}} />);
  });

  it('scale-zoom molecular closeup: enzyme không chạy vòng, không nhấp nhô', () => {
    expectStill(<MembraneMolecularCloseup state="diseased" severity={1} />);
    expectStill(<MembraneMolecularCloseup state="normal" severity={0} />);
  });

  it.each(SCIENTIFIC_HEPATIC_SUBJECTS)('scientific hepatic %s: hồng cầu không trôi', (subject) => {
    expectStill(<ScientificHepaticArtwork subject={subject} state="diseased" severity={1} cueProgress={{leak: 1, toxic: 1}} />);
    expectStill(<ScientificHepaticArtwork subject={subject} state="normal" severity={0} />);
  });

  it('medanim: hạt khí, hồng cầu, lysosome và ROS đứng yên sau khi đi xong một lượt', () => {
    // Các khung chọn nằm trong đoạn giữ của từng cảnh (không có nhãn/cảnh mới xuất hiện giữa hai khung).
    expectStill(<MedAnimAlveolarGasExchange />, 640, 700);
    expectStill(<MedAnimAtheroscleroticPlaqueRupture />, 650, 710);
    expectStill(<MedAnimMacrophagePhagocytosis />, 650, 710);
    expectStill(<MedAnimLiverEnzymeLeak />, 1000, 1060);
  });
});
