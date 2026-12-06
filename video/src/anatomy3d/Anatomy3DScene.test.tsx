import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {beforeEach, describe, expect, it, vi} from 'vitest';
import {brand} from '../anatomy/palette';
import {HealthVideo} from '../HealthVideo';
import {LAYOUTS, LayoutContext, SAFE_GAP, shortsCaptionSafeBox, type FrameLayout} from '../layout';
import {parseRenderInput, SceneSchema} from '../types';
import {
  ANATOMY3D_CREDIT_FONT_SIZE,
  ANATOMY3D_LABEL_FONT_SIZE,
  ANATOMY3D_ZOOM_BAR_FONT_SIZE,
  Anatomy3DScene,
  captionSafeBottomCanvasY,
  computeAnatomy3DCreditBox,
  computeAnatomy3DViewport,
  computeAnatomy3DZoomBarBox,
  computeSafeLabelBoxes,
  resolveActiveZoomTier,
  selectVisibleLabels,
  type Anatomy3DProps,
  type Anatomy3DSceneProps,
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

const BASE_NARRATION = 'Gan bắt đầu huy động nguồn nguyên liệu.';
const BASE_WORDS = [
  {text: 'Gan', start_frame: 0, end_frame: 1},
  {text: 'bắt', start_frame: 1, end_frame: 2},
  {text: 'đầu', start_frame: 2, end_frame: 3},
  {text: 'huy', start_frame: 3, end_frame: 4},
  {text: 'động', start_frame: 4, end_frame: 5},
];

const renderScene = (
  props: Partial<Anatomy3DSceneProps> = {},
  layout: FrameLayout = LAYOUTS.youtube_long,
) =>
  renderToStaticMarkup(
    <LayoutContext.Provider value={layout}>
      <Anatomy3DScene
        {...BASE_PROPS}
        narration={BASE_NARRATION}
        words={BASE_WORDS}
        durationInFrames={5}
        {...props}
      />
    </LayoutContext.Provider>,
  );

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
    const html0 = renderScene();
    expect(html0).toContain('data-active-tier="Cơ thể"');
    expect(html0).toContain('data-zoom-tier="Cơ thể" data-zoom-active="true"');
    expect(html0).toContain('data-zoom-tier="Gan" data-zoom-active="false"');

    remotionState.frame = 2;
    const html2 = renderScene();
    expect(html2).toContain('data-active-tier="Gan"');
    expect(html2).toContain('data-zoom-tier="Gan" data-zoom-active="true"');
    expect(html2).toContain('data-zoom-tier="Cơ thể" data-zoom-active="false"');

    remotionState.frame = 4;
    const html4 = renderScene();
    expect(html4).toContain('data-active-tier="Tế bào gan"');
    expect(html4).toContain('data-zoom-tier="Tế bào gan" data-zoom-active="true"');
  });

  it('caps simultaneous labels to at most 2 and keeps the 2 newest labels', () => {
    // At frame 1, all 3 labels are active: liver (fromFrame 0), kidney_l (fromFrame 1), portal_vein (fromFrame 1).
    // The 2 newest must be kidney_l and portal_vein; liver (oldest) is dropped.
    remotionState.frame = 1;
    const visible = selectVisibleLabels(BASE_PROPS.labels, FIXTURE_ANCHORS.frames['2'], 1);
    expect(visible.map((v) => v.label.anchor)).toEqual(['kidney_l', 'portal_vein']);

    const html = renderScene();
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
    const html = renderScene();
    const renderedBoxes = extractLabelBoxesFromHtml(html);
    expect(renderedBoxes.map((b) => b.anchor)).toEqual(['liver', 'kidney_l']);
    expect(html).not.toContain('data-anatomy3d-label="portal_vein"');
    expect(html).not.toContain('Tĩnh mạch cửa');
  });

  it('keeps every label pill within the 5% frame safe zone even for extreme edge anchors', () => {
    // On 0-based frame 3 (1-based key "4"), liver is at [20, 15] and kidney_l is at [1905, 1065].
    remotionState.frame = 3;
    const edgeLabels = [
      {anchor: 'liver', text: 'Gan cực sát mép trên trái', fromFrame: 0, toFrame: 4},
      {anchor: 'kidney_l', text: 'Thận cực sát mép dưới phải', fromFrame: 0, toFrame: 4},
    ];

    const visible = selectVisibleLabels(edgeLabels, FIXTURE_ANCHORS.frames['4'], 3);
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

    const html = renderScene({labels: edgeLabels}, LAYOUTS.youtube_long);
    const renderedBoxes = extractLabelBoxesFromHtml(html);
    expect(renderedBoxes).toHaveLength(2);
    for (const box of renderedBoxes) {
      expect(box.x).toBeGreaterThanOrEqual(minX);
      expect(box.x + box.w).toBeLessThanOrEqual(maxX);
      expect(box.y).toBeGreaterThanOrEqual(minY);
      expect(box.y + box.h).toBeLessThanOrEqual(maxY);
    }
  });

  it('renders OffthreadVideo, optional legend, closing credit, and enforces channel caption policy (9:16 on, 16:9 off)', () => {
    remotionState.frame = 0;
    const html16x9 = renderScene({}, LAYOUTS.youtube_long);
    expect(html16x9).toContain('<video');
    expect(html16x9).toContain('anatomy3d/s03-clean.mp4');
    expect(html16x9).toContain('data-anatomy3d-legend="true"');
    expect(html16x9).toContain('Glycerol');
    expect(html16x9).toContain('Glucose mới');
    expect(html16x9).not.toContain('data-anatomy3d-credit="true"');
    expect(html16x9).not.toContain('aria-label="Phụ đề đang đọc"');

    // 9:16 vertical_clip must render narration captions via Captions(variant="shorts").
    remotionState.width = 1080;
    remotionState.height = 1920;
    const html9x16 = renderScene({}, LAYOUTS.vertical_clip);
    expect(html9x16).toContain('aria-label="Phụ đề đang đọc"');
    expect(html9x16).toContain('Gan');

    // 9:16 labels must stay strictly above the Shorts caption safe box.
    const portraitAnchors: ProjectedAnchors = {
      fps: 30,
      width: 1080,
      height: 1920,
      frames: {'1': {liver: [540, 1850]}},
    };
    const captionCeiling = shortsCaptionSafeBox(LAYOUTS.vertical_clip, false).top - SAFE_GAP;
    expect(captionSafeBottomCanvasY(LAYOUTS.vertical_clip, 1080, 1920)).toBe(captionCeiling);
    const portraitHtml = renderScene(
      {
        anchors: portraitAnchors,
        labels: [{anchor: 'liver', text: 'Gan vùng đáy', fromFrame: 0, toFrame: 4}],
      },
      LAYOUTS.vertical_clip,
    );
    const portraitBoxes = extractLabelBoxesFromHtml(portraitHtml);
    expect(portraitBoxes).toHaveLength(1);
    expect(portraitBoxes[0].y + portraitBoxes[0].h).toBeLessThanOrEqual(captionCeiling);

    remotionState.frame = 4;
    remotionState.width = 1920;
    remotionState.height = 1080;
    const htmlEnd = renderScene({}, LAYOUTS.youtube_long);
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
          narration: BASE_NARRATION,
          words: BASE_WORDS,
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
    expect(html).not.toContain('aria-label="Phụ đề đang đọc"');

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

  it('uses R5-sized zoom bar and screen-space labels, enlarges 16:9 3D clips in 9:16, and wraps long attribution credit cleanly', () => {
    const longCredit =
      'Mô hình 3D: Z-Anatomy (CC BY-SA 4.0) · BodyParts3D © DBCLS (CC BY 4.0) · HuBMAP HRA (CC BY 4.0)';

    // Font size thresholds matching R5 standard.
    expect(ANATOMY3D_ZOOM_BAR_FONT_SIZE.landscape).toBeGreaterThanOrEqual(30);
    expect(ANATOMY3D_ZOOM_BAR_FONT_SIZE.portrait).toBeGreaterThanOrEqual(28);
    expect(ANATOMY3D_LABEL_FONT_SIZE.landscape).toBeGreaterThanOrEqual(30);
    expect(ANATOMY3D_LABEL_FONT_SIZE.portrait).toBeGreaterThanOrEqual(28);
    expect(ANATOMY3D_CREDIT_FONT_SIZE.portrait).toBeGreaterThanOrEqual(20);

    // 9:16 portrait with 16:9 (1920x1080) 3D clip enlarges subject well beyond naive 607.5px letterbox.
    const vpPortrait = computeAnatomy3DViewport(LAYOUTS.vertical_clip, 1920, 1080);
    const zoomBarPortrait = computeAnatomy3DZoomBarBox(LAYOUTS.vertical_clip);
    const captionCeiling = shortsCaptionSafeBox(LAYOUTS.vertical_clip, false).top - SAFE_GAP;
    expect(vpPortrait.contentBox.top).toBeGreaterThanOrEqual(zoomBarPortrait.top + zoomBarPortrait.height);
    expect(vpPortrait.contentBox.top + vpPortrait.contentBox.height).toBeLessThanOrEqual(captionCeiling);
    expect(vpPortrait.videoBox.height).toBeGreaterThan(800);

    // Long credit wraps within horizontal margins and stays strictly above 9:16 captions.
    const creditBoxPortrait = computeAnatomy3DCreditBox(LAYOUTS.vertical_clip, longCredit);
    expect(creditBoxPortrait.left).toBeGreaterThanOrEqual(48);
    expect(creditBoxPortrait.left + creditBoxPortrait.width).toBeLessThanOrEqual(
      LAYOUTS.vertical_clip.frame.width - 48,
    );
    expect(creditBoxPortrait.lines).toBeGreaterThanOrEqual(2);
    expect(creditBoxPortrait.top + creditBoxPortrait.height).toBeLessThanOrEqual(captionCeiling);

    // Render closing frame in 9:16 with 1920x1080 anchors: labels render in true 1080x1920 screen SVG space,
    // stay inside frame margins, clear zoom bar and credit, and credit allows wrapping.
    remotionState.frame = 4;
    remotionState.width = 1080;
    remotionState.height = 1920;
    const htmlPortrait = renderScene(
      {
        credit: longCredit,
        zoomChain: ['body', 'Vỏ thận'],
        zoomSteps: [{fromFrame: 0, tier: 'Vỏ thận'}],
      },
      LAYOUTS.vertical_clip,
    );
    expect(htmlPortrait).toContain('viewBox="0 0 1080 1920"');
    expect(htmlPortrait).toContain('font-size="28"');
    expect(htmlPortrait).toContain('Toàn thân');
    expect(htmlPortrait).toContain('→');
    expect(htmlPortrait).toContain('white-space:normal');
    expect(htmlPortrait).toContain('data-anatomy3d-credit="true"');

    const portraitBoxes = extractLabelBoxesFromHtml(htmlPortrait);
    expect(portraitBoxes.length).toBeGreaterThanOrEqual(1);
    for (const box of portraitBoxes) {
      expect(box.x).toBeGreaterThanOrEqual(Math.ceil(1080 * 0.05));
      expect(box.x + box.w).toBeLessThanOrEqual(1080 - Math.ceil(1080 * 0.05));
      expect(box.y).toBeGreaterThanOrEqual(zoomBarPortrait.top + zoomBarPortrait.height);
      expect(box.y + box.h).toBeLessThanOrEqual(creditBoxPortrait.top);
    }
    if (portraitBoxes.length === 2) {
      const [a, b] = portraitBoxes;
      const overlap =
        a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
      expect(overlap).toBe(false);
    }

    // 16:9 landscape labels render at 30px and zoom bar at 30px.
    remotionState.width = 1920;
    remotionState.height = 1080;
    const htmlLandscape = renderScene({credit: longCredit}, LAYOUTS.youtube_long);
    expect(htmlLandscape).toContain('viewBox="0 0 1920 1080"');
    expect(htmlLandscape).toContain('font-size="30"');
    expect(htmlLandscape).toContain('font-size:30px');
  });
});
