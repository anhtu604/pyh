import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {beforeEach, describe, expect, it, vi} from 'vitest';
import {brand} from '../anatomy/palette';
import {HealthVideo} from '../HealthVideo';
import {parseRenderInput, SceneSchema} from '../types';
import {
  Anatomy3DScene,
  computeSafeLabelBoxes,
  resolveActiveZoomTier,
  selectVisibleLabels,
  type Anatomy3DProps,
  type ProjectedAnchors,
} from './Anatomy3DScene';

const remotionState = vi.hoisted(() => ({
  frame: 0,
  width: 1920,
  height: 1080,
  fps: 30,
  durationInFrames: 5,
}));

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Audio: 'audio',
  Img: 'img',
  OffthreadVideo: 'video',
  Sequence: 'section',
  interpolate: () => 1,
  spring: () => 1,
  staticFile: (path: string) => path,
  useCurrentFrame: () => remotionState.frame,
  useVideoConfig: () => ({
    fps: remotionState.fps,
    width: remotionState.width,
    height: remotionState.height,
    durationInFrames: remotionState.durationInFrames,
  }),
}));

// Small 5-frame, 3-anchor synthetic fixture (never embeds the 465 KB production JSON).
const FIXTURE_ANCHORS: ProjectedAnchors = {
  fps: 30,
  width: 1920,
  height: 1080,
  frames: {
    '1': {
      liver: [930, 380],
      kidney_l: [1080, 520],
      portal_vein: [860, 600],
    },
    '2': {
      liver: [940, 390],
      kidney_l: [1090, 530],
      portal_vein: [870, 610],
    },
    '3': {
      // portal_vein intentionally missing on 1-based frame 3 (0-based frame 2)
      liver: [950, 400],
      kidney_l: [1100, 540],
    },
    '4': {
      // Extreme near-edge anchors to verify >= 5% safe-zone clamping
      liver: [20, 15],
      kidney_l: [1905, 1065],
      portal_vein: [960, 540],
    },
    '5': {
      liver: [960, 420],
      kidney_l: [1110, 560],
      portal_vein: [880, 620],
    },
  },
};

const BASE_PROPS: Anatomy3DProps = {
  clipSrc: 'anatomy3d/s03-clean.mp4',
  anchors: FIXTURE_ANCHORS,
  zoomChain: ['Cơ thể', 'Gan', 'Tế bào gan'],
  zoomSteps: [
    {fromFrame: 0, tier: 'Cơ thể'},
    {fromFrame: 2, tier: 'Gan'},
    {fromFrame: 4, tier: 'Tế bào gan'},
  ],
  labels: [
    {anchor: 'liver', text: 'Gan', fromFrame: 0, toFrame: 4},
    {anchor: 'kidney_l', text: 'Vỏ thận', fromFrame: 1, toFrame: 4},
    {anchor: 'portal_vein', text: 'Tĩnh mạch cửa', fromFrame: 1, toFrame: 3},
  ],
  legend: [
    {color: brand.teal, text: 'Glycerol'},
    {color: brand.yellow, text: 'Glucose mới'},
  ],
  credit: 'Mô hình 3D: BodyParts3D © DBCLS (CC BY 4.0)',
};

const extractLabelBoxesFromHtml = (html: string) => {
  const matches = [
    ...html.matchAll(
      /data-anatomy3d-label="([^"]+)"\s+data-label-x="(\d+)"\s+data-label-y="(\d+)"\s+data-label-w="(\d+)"\s+data-label-h="(\d+)"/g,
    ),
  ];
  return matches.map((m) => ({
    anchor: m[1],
    x: Number(m[2]),
    y: Number(m[3]),
    w: Number(m[4]),
    h: Number(m[5]),
  }));
};

describe('Anatomy3DScene', () => {
  beforeEach(() => {
    remotionState.frame = 0;
    remotionState.width = 1920;
    remotionState.height = 1080;
    remotionState.fps = 30;
    remotionState.durationInFrames = 5;
  });

  it('highlights the active zoom tier according to the current frame', () => {
    expect(resolveActiveZoomTier(BASE_PROPS.zoomChain, BASE_PROPS.zoomSteps, 0)).toBe('Cơ thể');
    expect(resolveActiveZoomTier(BASE_PROPS.zoomChain, BASE_PROPS.zoomSteps, 1)).toBe('Cơ thể');
    expect(resolveActiveZoomTier(BASE_PROPS.zoomChain, BASE_PROPS.zoomSteps, 2)).toBe('Gan');
    expect(resolveActiveZoomTier(BASE_PROPS.zoomChain, BASE_PROPS.zoomSteps, 4)).toBe('Tế bào gan');

    remotionState.frame = 0;
    const html0 = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    expect(html0).toContain('data-active-tier="Cơ thể"');
    expect(html0).toContain('data-zoom-tier="Cơ thể" data-zoom-active="true"');
    expect(html0).toContain('data-zoom-tier="Gan" data-zoom-active="false"');

    remotionState.frame = 2;
    const html2 = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    expect(html2).toContain('data-active-tier="Gan"');
    expect(html2).toContain('data-zoom-tier="Gan" data-zoom-active="true"');
    expect(html2).toContain('data-zoom-tier="Cơ thể" data-zoom-active="false"');

    remotionState.frame = 4;
    const html4 = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    expect(html4).toContain('data-active-tier="Tế bào gan"');
    expect(html4).toContain('data-zoom-tier="Tế bào gan" data-zoom-active="true"');
  });

  it('caps simultaneous labels to at most 2 and keeps the 2 newest labels', () => {
    // At frame 1, all 3 labels are active: liver (fromFrame 0), kidney_l (fromFrame 1), portal_vein (fromFrame 1).
    // The 2 newest must be kidney_l and portal_vein; liver (oldest) is dropped.
    remotionState.frame = 1;
    const visible = selectVisibleLabels(BASE_PROPS.labels, FIXTURE_ANCHORS.frames['2'], 1);
    expect(visible.map((v) => v.label.anchor)).toEqual(['kidney_l', 'portal_vein']);

    const html = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    const renderedBoxes = extractLabelBoxesFromHtml(html);
    expect(renderedBoxes).toHaveLength(2);
    expect(renderedBoxes.map((b) => b.anchor)).toEqual(['kidney_l', 'portal_vein']);
    expect(html).toContain('Vỏ thận');
    expect(html).toContain('Tĩnh mạch cửa');
    expect(html).not.toContain('data-anatomy3d-label="liver"');
  });

  it('hides any label whose anchor is missing on the current frame', () => {
    // On 0-based frame 2 (1-based key "3"), portal_vein is missing from anchors.
    remotionState.frame = 2;
    const html = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    const renderedBoxes = extractLabelBoxesFromHtml(html);
    expect(renderedBoxes.map((b) => b.anchor)).toEqual(['liver', 'kidney_l']);
    expect(html).not.toContain('data-anatomy3d-label="portal_vein"');
    expect(html).not.toContain('Tĩnh mạch cửa');
  });

  it('keeps every label pill within the 5% frame safe zone even for extreme edge anchors', () => {
    // On 0-based frame 3 (1-based key "4"), liver is at [20, 15] and kidney_l is at [1905, 1065].
    remotionState.frame = 3;
    const edgeProps: Anatomy3DProps = {
      ...BASE_PROPS,
      labels: [
        {anchor: 'liver', text: 'Gan cực sát mép trên trái', fromFrame: 0, toFrame: 4},
        {anchor: 'kidney_l', text: 'Thận cực sát mép dưới phải', fromFrame: 0, toFrame: 4},
      ],
    };

    const visible = selectVisibleLabels(edgeProps.labels, FIXTURE_ANCHORS.frames['4'], 3);
    const boxes = computeSafeLabelBoxes(visible, 1920, 1080, 3);
    expect(boxes).toHaveLength(2);

    const minX = 1920 * 0.05;
    const maxX = 1920 * 0.95;
    const minY = 1080 * 0.05;
    const maxY = 1080 * 0.95;

    for (const box of boxes) {
      expect(box.x0).toBeGreaterThanOrEqual(minX);
      expect(box.x0 + box.width).toBeLessThanOrEqual(maxX);
      expect(box.y0).toBeGreaterThanOrEqual(minY);
      expect(box.y0 + box.height).toBeLessThanOrEqual(maxY);
    }

    const html = renderToStaticMarkup(<Anatomy3DScene {...edgeProps} durationInFrames={5} />);
    const renderedBoxes = extractLabelBoxesFromHtml(html);
    expect(renderedBoxes).toHaveLength(2);
    for (const box of renderedBoxes) {
      expect(box.x).toBeGreaterThanOrEqual(minX);
      expect(box.x + box.w).toBeLessThanOrEqual(maxX);
      expect(box.y).toBeGreaterThanOrEqual(minY);
      expect(box.y + box.h).toBeLessThanOrEqual(maxY);
    }
  });

  it('renders OffthreadVideo, optional legend, and closing credit without subtitles', () => {
    remotionState.frame = 0;
    const htmlStart = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    expect(htmlStart).toContain('<video');
    expect(htmlStart).toContain('anatomy3d/s03-clean.mp4');
    expect(htmlStart).toContain('data-anatomy3d-legend="true"');
    expect(htmlStart).toContain('Glycerol');
    expect(htmlStart).toContain('Glucose mới');
    expect(htmlStart).not.toContain('data-anatomy3d-credit="true"');
    expect(htmlStart).not.toContain('aria-label="Phụ đề đang đọc"');

    remotionState.frame = 4;
    const htmlEnd = renderToStaticMarkup(<Anatomy3DScene {...BASE_PROPS} durationInFrames={5} />);
    expect(htmlEnd).toContain('data-anatomy3d-credit="true"');
    expect(htmlEnd).toContain('BodyParts3D © DBCLS (CC BY 4.0)');
  });

  it('dispatches visual="anatomy_3d" to Anatomy3DScene inside HealthVideo and validates schema', () => {
    const parsed = parseRenderInput({
      schema_version: '1.0',
      title: 'PYH 3D test',
      audio_file: 'audio/silence.wav',
      format_profile: 'youtube_long',
      width: 1920,
      height: 1080,
      fps: 30,
      scenes: [
        {
          schema_version: '1.0',
          id: 'S03',
          start_frame: 0,
          duration_frames: 5,
          narration: 'Gan bắt đầu huy động nguồn nguyên liệu.',
          visual: 'anatomy_3d',
          anatomy3d: BASE_PROPS,
          visual_assets: [],
        },
      ],
    });

    const provider = HealthVideo(parsed) as React.ReactElement<{children: React.ReactElement}>;
    const fill = provider.props.children as React.ReactElement<{children: React.ReactNode}>;
    const sequence = React.Children.toArray(fill.props.children)[1] as React.ReactElement<{
      children: React.ReactNode;
    }>;
    const sequenceChildren = React.Children.toArray(sequence.props.children);
    expect(
      sequenceChildren.some((child) => React.isValidElement(child) && child.type === Anatomy3DScene),
    ).toBe(true);

    const html = renderToStaticMarkup(<HealthVideo {...parsed} />);
    expect(html).toContain('data-anatomy3d-scene="true"');
    expect(html).toContain('anatomy3d/s03-clean.mp4');

    // Schema rejects missing anatomy3d payload on anatomy_3d visual, and rejects payload on non-anatomy_3d visual.
    expect(
      SceneSchema.safeParse({
        id: 'S03',
        start_frame: 0,
        duration_frames: 5,
        narration: 'Thiếu payload 3D.',
        visual: 'anatomy_3d',
      }).success,
    ).toBe(false);
    expect(
      SceneSchema.safeParse({
        id: 'S04',
        start_frame: 0,
        duration_frames: 5,
        narration: 'Sai visual.',
        visual: 'whiteboard',
        anatomy3d: BASE_PROPS,
      }).success,
    ).toBe(false);
  });
});
