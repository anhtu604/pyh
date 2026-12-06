import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  boxesIntersect,
  captionBox,
  LAYOUTS,
  LayoutContext,
  shortsCaptionSafeBox,
  type Box,
  type FrameLayout,
} from '../../layout';
import {ResolvedR5ShotSchema, type ResolvedR5Shot} from '../../types';
import {
  computeCreditPagination,
  CREDIT_MAX_PAGE_FRAMES,
  CREDIT_MAX_PAGE_SECONDS,
  CreditCard,
} from './CreditCard';
import {
  computeDistributionGeometry,
  ReferenceDistribution,
} from './ReferenceDistribution';
import {
  computeScaleChainAnatomyState,
  computeScaleChainGeometry,
  R5_PALETTE,
  ScaleChain,
  type R5RevisionAsset,
  type ScaleTier,
} from './ScaleChain';
import {computeStoryShotGeometry, StoryShot} from './StoryShot';
import {
  computeTakeawayGeometry,
  R5_MAX_MASCOT_AREA_RATIO,
  R5_MAX_TAKEAWAY_WORDS,
  TakeawayCard,
} from './TakeawayCard';
import {
  computeVnLabSheetGeometry,
  VN_LAB_COLUMNS,
  VN_LAB_EMPTY_CELL,
  VnLabSheet,
} from './VnLabSheet';
import {computeZoomChainGeometry, ZoomChain} from './ZoomChain';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 15,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 180}),
}));

const makeShot = (overrides: Partial<ResolvedR5Shot> = {}): ResolvedR5Shot =>
  ResolvedR5ShotSchema.parse({
    id: 'SH01',
    kind: 'mechanism',
    tier: 'organ',
    component: 'ZoomChain',
    asset_paths: ['assets/medanim/sample-organ.svg'],
    question_ids: ['Q1'],
    start_frame: 0,
    end_frame: 240,
    actions: [
      {
        actor: 'marker',
        compartment: 'tissue',
        change: 'highlight',
        outcome: 'localized',
        start_frame: 10,
        end_frame: 120,
      },
    ],
    text_windows: [],
    ...overrides,
  });

const revisionAssets: R5RevisionAsset[] = [
  {
    id: 'sample-organ',
    path: 'assets/medanim/sample-organ.svg',
    name: 'Mô hình cơ quan mẫu',
    author: 'Tác giả A',
    repository: 'Kho A',
    license: 'Public Domain',
  },
  {
    id: 'mascot-explain',
    path: 'assets/brand/mascot/explain.png',
    name: 'Mascot giải thích',
    author: 'PYH Brand',
    license: 'Internal',
  },
];

const renderWithLayout = (element: React.ReactElement, layout: FrameLayout): string =>
  renderToStaticMarkup(
    <LayoutContext.Provider value={layout}>{element}</LayoutContext.Provider>,
  );

const assertClearsPortraitCaptions = (box: Box, layout: FrameLayout): void => {
  expect(boxesIntersect(box, captionBox(layout))).toBe(false);
  expect(boxesIntersect(box, shortsCaptionSafeBox(layout, false))).toBe(false);
  expect(boxesIntersect(box, shortsCaptionSafeBox(layout, true))).toBe(false);
};

describe('ScaleChain', () => {
  const customTiers: ScaleTier[] = [
    {id: 'body', label: 'Cơ thể'},
    {id: 'vessel', label: 'Mạch máu'},
    {id: 'wall', label: 'Thành mạch'},
    {id: 'endothelium', label: 'Nội mô'},
    {id: 'molecule', label: 'Phân tử'},
  ];

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('renders prop-driven tiers and highlights active tier in %s', (label, layout) => {
    const shot = makeShot({component: 'ScaleChain', tier: 'wall'});
    const geom = computeScaleChainGeometry(layout, customTiers, shot.tier);
    const html = renderWithLayout(
      <ScaleChain shot={shot} layout={layout} tiers={customTiers} frame={20} />,
      layout,
    );

    expect(html).toContain('data-r5-component="ScaleChain"');
    expect(html).toContain(`data-layout="${label}"`);
    expect(html).toContain('data-active-tier="wall"');
    expect(html).toContain('Thành mạch');
    // Must not hardcode liver-specific tiers.
    expect(html).not.toContain('Tiểu thùy');
    expect(html).not.toContain('Xoang mạch');
    expect(html).toContain(R5_PALETTE.teal);

    if (label === '9:16') {
      expect(geom.compacted).toBe(true);
      assertClearsPortraitCaptions(geom.box, layout);
    } else {
      expect(geom.compacted).toBe(false);
      expect(html).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)(
    'renders registered anatomy diagram and updates across shot.actions cues in %s',
    (label, layout) => {
      const shot = makeShot({
        id: 'SH-ESOPHAGUS',
        component: 'ScaleChain',
        tier: 'organ',
        start_frame: 0,
        end_frame: 180,
        actions: [
          {
            actor: 'bolus',
            compartment: 'esophagus',
            change: 'swallow',
            outcome: 'descend',
            start_frame: 0,
            end_frame: 60,
          },
          {
            actor: 'bolus',
            compartment: 'aortic_arch',
            change: 'press',
            outcome: 'compress',
            start_frame: 60,
            end_frame: 120,
          },
          {
            actor: 'bone',
            compartment: 'wall',
            change: 'penetrate',
            outcome: 'impacted',
            start_frame: 120,
            end_frame: 180,
          },
        ],
        text_windows: [
          {
            kind: 'label',
            text: 'Chỗ hẹp cung động mạch chủ',
            claim_ids: ['C01'],
            exception_reason: null,
            start_frame: 60,
            end_frame: 150,
          },
        ],
      });
      const anatomy = {
        subject: 'esophagus_aortic_arch_impaction' as const,
        state: 'diseased' as const,
        severity: 0.85,
        motion: 'progressive',
      };
      const earlyState = computeScaleChainAnatomyState(shot, layout, anatomy, 15);
      const midState = computeScaleChainAnatomyState(shot, layout, anatomy, 90);
      const lateState = computeScaleChainAnatomyState(shot, layout, anatomy, 150);

      const earlyHtml = renderWithLayout(
        <ScaleChain shot={shot} layout={layout} tiers={customTiers} anatomy={anatomy} frame={15} />,
        layout,
      );
      const midHtml = renderWithLayout(
        <ScaleChain shot={shot} layout={layout} tiers={customTiers} anatomy={anatomy} frame={90} />,
        layout,
      );
      const lateHtml = renderWithLayout(
        <ScaleChain shot={shot} layout={layout} tiers={customTiers} anatomy={anatomy} frame={150} />,
        layout,
      );

      expect(earlyHtml).toContain('data-r5-component="ScaleChain"');
      expect(earlyHtml).toContain('data-scalechain-anatomy-stage="true"');
      expect(earlyHtml).toContain('data-anatomy-subject="esophagus_aortic_arch_impaction"');
      expect(earlyHtml).toContain('data-layer="esophagus-aortic-arch"');
      expect(earlyHtml).toContain('data-active-action-index="0"');
      expect(midHtml).toContain('data-active-action-index="1"');
      expect(midHtml).toContain('Chỗ hẹp cung động mạch chủ');
      expect(lateHtml).toContain('data-active-action-index="2"');

      expect(earlyState.activeActionIndex).toBe(0);
      expect(midState.activeActionIndex).toBe(1);
      expect(lateState.activeActionIndex).toBe(2);
      expect(lateState.camera.scale).toBeGreaterThan(earlyState.camera.scale);
      expect(lateState.visibleLabels.length).toBeGreaterThan(earlyState.visibleLabels.length);
      expect(earlyHtml).not.toBe(midHtml);
      expect(midHtml).not.toBe(lateHtml);

      if (label === '9:16') {
        assertClearsPortraitCaptions(earlyState.stageBox, layout);
      }
    },
  );

  it('does not trigger fallback cue animations when action change/outcome do not match CUE_ACTIONS', () => {
    const shot = makeShot({
      id: 'SH-UNMATCHED-CUE',
      component: 'ScaleChain',
      tier: 'organ',
      start_frame: 0,
      end_frame: 120,
      actions: [
        {
          actor: 'muscle',
          compartment: 'fiber',
          change: 'dinh_vi_mo_co',
          outcome: 'hien_hoat_dong_tao_protein',
          start_frame: 0,
          end_frame: 60,
        },
        {
          actor: 'muscle',
          compartment: 'fiber',
          change: 'cap_nguyen_lieu_cho_co',
          outcome: 'duy_tri_tong_hop_protein',
          start_frame: 60,
          end_frame: 120,
        },
      ],
    });
    const anatomy = {
      subject: 'muscle_protein_turnover' as const,
      state: 'normal' as const,
      severity: 0.0,
      motion: 'progressive',
    };
    const early = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomy, 30);
    const late = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomy, 90);

    expect(early.activeActionIndex).toBe(0);
    expect(late.activeActionIndex).toBe(1);
    expect(late.visibleLabels.length).toBeGreaterThanOrEqual(early.visibleLabels.length);
    expect(early.cueProgress).toBeDefined();
    expect(late.cueProgress).toBeDefined();
    expect(Object.keys(early.cueProgress ?? {}).length).toBeGreaterThan(0);
    for (const val of Object.values(early.cueProgress ?? {})) {
      expect(val).toBe(0);
    }
    for (const val of Object.values(late.cueProgress ?? {})) {
      expect(val).toBe(0);
    }
  });
});

describe('ZoomChain', () => {
  const tiers: ScaleTier[] = [
    {id: 'body', label: 'Cơ thể'},
    {id: 'organ', label: 'Cơ quan'},
    {id: 'tissue', label: 'Mô'},
  ];

  const baseProps = {
    shot: makeShot({component: 'ZoomChain', tier: 'body'}),
    assets: revisionAssets,
    fromAnchor: {tierId: 'body', x: 0.42, y: 0.45},
    toAnchor: {tierId: 'organ', x: 0.62, y: 0.54, radius: 52},
    landmarks: [
      {id: 'lm-1', label: 'Vùng định vị A', x: 0.25, y: 0.35, claimIds: ['C01']},
      {id: 'lm-2', label: 'Vùng định vị B', x: 0.72, y: 0.92, claimIds: ['C02']},
    ],
    tiers,
    frame: 230,
  };

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('connects from/to anchors with landmarks and preserves orientation in %s', (label, layout) => {
    const geom = computeZoomChainGeometry({...baseProps, layout});
    const html = renderWithLayout(<ZoomChain {...baseProps} layout={layout} />, layout);

    expect(html).toContain('data-r5-component="ZoomChain"');
    expect(html).toContain('data-from-tier="body"');
    expect(html).toContain('data-to-tier="organ"');
    expect(html).toContain('data-anchor-connector="true"');
    expect(html).toContain('PHẢI (cơ thể)');
    expect(html).toContain('TRÁI (cơ thể)');
    expect(html).toContain('Vùng định vị A');
    expect(html).toContain('Vùng định vị B');
    expect(html).toContain('static://assets/medanim/sample-organ.svg');
    expect(geom.landmarkBoxes.length).toBeGreaterThanOrEqual(1);
    expect(geom.camera.scale).toBeGreaterThan(1);
    expect(geom.fromPoint.tierId).toBe('body');
    expect(geom.toPoint.tierId).toBe('organ');

    if (label === '9:16') {
      assertClearsPortraitCaptions(geom.stageBox, layout);
      for (const landmark of geom.landmarkBoxes) {
        assertClearsPortraitCaptions(landmark.box, layout);
      }
    } else {
      expect(html).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });

  it('rejects missing landmarks so every zoom has >= 1 positioning region', () => {
    expect(() =>
      renderWithLayout(
        <ZoomChain {...baseProps} layout={LAYOUTS.youtube_long} landmarks={[]} />,
        LAYOUTS.youtube_long,
      ),
    ).toThrow(/landmark/i);
  });

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)(
    'clamps every visible landmark box inside safe frame across all zoom frames in %s',
    (label, layout) => {
      const shot = makeShot({
        id: 'SH-ZOOM-SWEEP',
        component: 'ZoomChain',
        tier: 'body',
        start_frame: 0,
        end_frame: 361,
      });
      const edgeLandmarks = [
        {id: 'lm-tl', label: 'Góc trên trái thận', x: 0.02, y: 0.02, claimIds: ['C01']},
        {id: 'lm-s04-1', label: 'Hai quả thận', x: 0.28, y: 0.34, claimIds: ['C01']},
        {id: 'lm-s04-2', label: 'Hệ tiết niệu', x: 0.52, y: 0.56, claimIds: ['C02']},
        {id: 'lm-s04-3', label: 'Lọc 200 L/ngày', x: 0.76, y: 0.78, claimIds: ['C03']},
        {id: 'lm-br', label: 'Đáy khung hình cực sát mép', x: 0.98, y: 0.98, claimIds: ['C04']},
      ];
      const transitionFrames = 20;
      const zoomStart = shot.end_frame - transitionFrames;

      for (let f = zoomStart; f <= shot.end_frame; f += 1) {
        const geom = computeZoomChainGeometry({
          shot,
          layout,
          assets: revisionAssets,
          fromAnchor: {tierId: 'body', x: 0.38, y: 0.46},
          toAnchor: {tierId: 'organ', x: 0.62, y: 0.54, radius: 48},
          landmarks: edgeLandmarks,
          transitionFrames,
          frame: f,
        });
        const visible = geom.landmarkBoxes.filter((item) => item.visible);
        expect(visible.length).toBeGreaterThanOrEqual(1);
        for (const item of visible) {
          expect(item.box.left).toBeGreaterThanOrEqual(0);
          expect(item.box.top).toBeGreaterThanOrEqual(0);
          expect(item.box.left + item.box.width).toBeLessThanOrEqual(layout.frame.width);
          expect(item.box.top + item.box.height).toBeLessThanOrEqual(layout.frame.height);
          if (label === '9:16') {
            assertClearsPortraitCaptions(item.box, layout);
          }
        }
        for (let i = 0; i < visible.length; i += 1) {
          for (let j = i + 1; j < visible.length; j += 1) {
            expect(boxesIntersect(visible[i].box, visible[j].box)).toBe(false);
          }
        }
      }
    },
  );

  it('renders landmarks in screen-space data-zoom-landmarks outside data-zoom-camera and upgrades orientation badges', () => {
    const html = renderWithLayout(<ZoomChain {...baseProps} layout={LAYOUTS.youtube_long} />, LAYOUTS.youtube_long);
    const cameraIdx = html.indexOf('data-zoom-camera="true"');
    const landmarksIdx = html.indexOf('data-zoom-landmarks="true"');
    const firstPillIdx = html.indexOf('data-landmark-id=');

    expect(cameraIdx).toBeGreaterThan(-1);
    expect(landmarksIdx).toBeGreaterThan(cameraIdx);
    expect(firstPillIdx).toBeGreaterThan(landmarksIdx);
    expect(html).toContain('data-landmark-leader=');
    expect(html).toContain('font-size:30px');
    expect(html).toContain(`color:${R5_PALETTE.navy}`);
  });

  it('reveals uncued landmarks sequentially starting from only the first landmark at frame 0', () => {
    const shot = makeShot({
      id: 'SH-SEQ-UNCUED',
      component: 'ZoomChain',
      tier: 'body',
      start_frame: 0,
      end_frame: 300,
    });
    const landmarks = [
      {id: 'lm-1', label: 'Mốc thứ nhất', x: 0.28, y: 0.34, claimIds: ['C01']},
      {id: 'lm-2', label: 'Mốc thứ hai', x: 0.52, y: 0.56, claimIds: ['C02']},
      {id: 'lm-3', label: 'Mốc thứ ba', x: 0.76, y: 0.78, claimIds: ['C03']},
    ];

    const f0Geom = computeZoomChainGeometry({
      shot,
      layout: LAYOUTS.youtube_long,
      assets: revisionAssets,
      fromAnchor: {tierId: 'body', x: 0.38, y: 0.46},
      toAnchor: {tierId: 'organ', x: 0.62, y: 0.54},
      landmarks,
      frame: 0,
    });
    const f0Html = renderWithLayout(
      <ZoomChain
        shot={shot}
        layout={LAYOUTS.youtube_long}
        assets={revisionAssets}
        fromAnchor={{tierId: 'body', x: 0.38, y: 0.46}}
        toAnchor={{tierId: 'organ', x: 0.62, y: 0.54}}
        landmarks={landmarks}
        tiers={tiers}
        frame={0}
      />,
      LAYOUTS.youtube_long,
    );

    expect(f0Geom.landmarkBoxes[0].visible).toBe(true);
    expect(f0Geom.landmarkBoxes[0].active).toBe(true);
    expect(f0Geom.landmarkBoxes[0].opacity).toBeGreaterThanOrEqual(0.94);
    expect(f0Geom.landmarkBoxes[1].visible).toBe(false);
    expect(f0Geom.landmarkBoxes[2].visible).toBe(false);
    expect(f0Html).toContain('Mốc thứ nhất');
    expect(f0Html).not.toContain('Mốc thứ hai');
    expect(f0Html).not.toContain('Mốc thứ ba');

    // stepFrames = floor(280 / 3) = 93 -> landmark 2 reveals at 93, landmark 3 at 186
    const f120Geom = computeZoomChainGeometry({
      shot,
      layout: LAYOUTS.youtube_long,
      assets: revisionAssets,
      fromAnchor: {tierId: 'body', x: 0.38, y: 0.46},
      toAnchor: {tierId: 'organ', x: 0.62, y: 0.54},
      landmarks,
      frame: 120,
    });
    expect(f120Geom.landmarkBoxes[0].visible).toBe(true);
    expect(f120Geom.landmarkBoxes[0].active).toBe(false);
    expect(f120Geom.landmarkBoxes[0].opacity).toBe(0.58);
    expect(f120Geom.landmarkBoxes[1].visible).toBe(true);
    expect(f120Geom.landmarkBoxes[1].active).toBe(true);
    expect(f120Geom.landmarkBoxes[2].visible).toBe(false);

    const f220Geom = computeZoomChainGeometry({
      shot,
      layout: LAYOUTS.youtube_long,
      assets: revisionAssets,
      fromAnchor: {tierId: 'body', x: 0.38, y: 0.46},
      toAnchor: {tierId: 'organ', x: 0.62, y: 0.54},
      landmarks,
      frame: 220,
    });
    expect(f220Geom.landmarkBoxes[2].visible).toBe(true);
    expect(f220Geom.landmarkBoxes[2].active).toBe(true);
    expect(f220Geom.camera.scale).toBeGreaterThan(1);
  });

  it('hides timed overview landmarks during zoom phase and maps storyboard scale_bar tiers by active landmark', () => {
    const shot = makeShot({
      id: 'SH-S04-TIMED',
      component: 'ZoomChain',
      tier: 'organ',
      start_frame: 0,
      end_frame: 361,
    });
    const timedLandmarks = [
      {id: 'lm-1', label: 'Hai quả thận', x: 0.28, y: 0.34, claimIds: ['C01'], startFrame: 0, endFrame: 100},
      {id: 'lm-2', label: 'Hệ tiết niệu', x: 0.52, y: 0.56, claimIds: ['C02'], startFrame: 100, endFrame: 234},
      {id: 'lm-3', label: 'Lọc 200 L/ngày', x: 0.76, y: 0.78, claimIds: ['C03'], startFrame: 234, endFrame: 361},
    ];
    const storyboardScaleTiers: ScaleTier[] = [
      {id: 'tier-0', label: 'Hai quả thận'},
      {id: 'tier-1', label: 'Hệ tiết niệu'},
      {id: 'tier-2', label: 'Nephron'},
    ];

    const midHtml = renderWithLayout(
      <ZoomChain
        shot={shot}
        layout={LAYOUTS.youtube_long}
        assets={revisionAssets}
        fromAnchor={{tierId: 'organ', x: 0.38, y: 0.46}}
        toAnchor={{tierId: 'cellular', x: 0.62, y: 0.54}}
        landmarks={timedLandmarks}
        tiers={storyboardScaleTiers}
        frame={150}
      />,
      LAYOUTS.youtube_long,
    );
    expect(midHtml).toContain('data-active-tier="tier-1"');
    expect(midHtml).toContain('Hai quả thận');
    expect(midHtml).toContain('Hệ tiết niệu');
    expect(midHtml).not.toContain('Lọc 200 L/ngày');

    const zoomHtml = renderWithLayout(
      <ZoomChain
        shot={shot}
        layout={LAYOUTS.vertical_clip}
        assets={revisionAssets}
        fromAnchor={{tierId: 'organ', x: 0.38, y: 0.46}}
        toAnchor={{tierId: 'cellular', x: 0.62, y: 0.54}}
        landmarks={timedLandmarks}
        tiers={storyboardScaleTiers}
        frame={350}
      />,
      LAYOUTS.vertical_clip,
    );
    expect(zoomHtml).toContain('data-active-tier="tier-2"');
    expect(zoomHtml).toContain('Lọc 200 L/ngày');
    expect(zoomHtml).not.toContain('data-landmark-id="lm-1"');
    expect(zoomHtml).not.toContain('data-landmark-id="lm-2"');
  });

  it('keeps portrait zoom clipped inside stageBox and orientation badges clear of ScaleChain and frame edges', () => {
    const layout = LAYOUTS.vertical_clip;
    const shot = makeShot({
      id: 'SH-S05-PORTRAIT',
      component: 'ZoomChain',
      tier: 'physiology',
      start_frame: 0,
      end_frame: 120,
    });
    const portraitTiers: ScaleTier[] = [
      {id: 'physiology', label: 'Sinh lý'},
      {id: 'evidence', label: 'Bằng chứng'},
    ];
    const geom = computeZoomChainGeometry({
      shot,
      layout,
      assets: revisionAssets,
      fromAnchor: {tierId: 'physiology', x: 0.38, y: 0.46},
      toAnchor: {tierId: 'evidence', x: 0.62, y: 0.54, radius: 48},
      landmarks: [{id: 'lm-1', label: 'Sinh lý đường', x: 0.28, y: 0.34, claimIds: ['C01']}],
      frame: 120,
    });
    const scaleGeom = computeScaleChainGeometry(layout, portraitTiers, 'physiology');
    const html = renderWithLayout(
      <ZoomChain
        shot={shot}
        layout={layout}
        assets={revisionAssets}
        fromAnchor={{tierId: 'physiology', x: 0.38, y: 0.46}}
        toAnchor={{tierId: 'evidence', x: 0.62, y: 0.54, radius: 48}}
        landmarks={[{id: 'lm-1', label: 'Sinh lý đường', x: 0.28, y: 0.34, claimIds: ['C01']}]}
        tiers={portraitTiers}
        frame={120}
      />,
      layout,
    );

    // Stage viewport must wrap the camera (overflow:hidden clips zoomed organ inside stageBox).
    const stageIdx = html.indexOf('data-zoom-stage="true"');
    const cameraIdx = html.indexOf('data-zoom-camera="true"');
    const orientIdx = html.indexOf('data-orientation-side="right"');
    expect(stageIdx).toBeGreaterThan(-1);
    expect(cameraIdx).toBeGreaterThan(stageIdx);
    expect(orientIdx).toBeGreaterThan(cameraIdx);

    // Stage box stays within frame and clears portrait captions (3D.33).
    expect(geom.stageBox.left).toBeGreaterThanOrEqual(0);
    expect(geom.stageBox.top).toBeGreaterThanOrEqual(scaleGeom.box.top + scaleGeom.box.height);
    expect(geom.stageBox.left + geom.stageBox.width).toBeLessThanOrEqual(layout.frame.width);
    assertClearsPortraitCaptions(geom.stageBox, layout);

    // Both orientation badges stay inside stageBox, clear ScaleChain, and do not overlap each other or landmarks.
    expect(geom.orientationBadgeBoxes).toHaveLength(2);
    expect(boxesIntersect(geom.orientationBadgeBoxes[0], geom.orientationBadgeBoxes[1])).toBe(false);
    for (const badge of geom.orientationBadgeBoxes) {
      expect(badge.left).toBeGreaterThanOrEqual(geom.stageBox.left);
      expect(badge.left + badge.width).toBeLessThanOrEqual(geom.stageBox.left + geom.stageBox.width);
      expect(badge.top).toBeGreaterThanOrEqual(geom.stageBox.top);
      expect(badge.top + badge.height).toBeLessThanOrEqual(geom.stageBox.top + geom.stageBox.height);
      expect(boxesIntersect(badge, scaleGeom.box)).toBe(false);
      for (const lm of geom.landmarkBoxes.filter((item) => item.visible)) {
        expect(boxesIntersect(badge, lm.box)).toBe(false);
      }
    }
  });
});

describe('TakeawayCard', () => {
  const shot = makeShot({
    component: 'TakeawayCard',
    asset_paths: ['assets/brand/mascot/explain.png'],
  });
  const mascot = {
    assetPath: 'assets/brand/mascot/explain.png',
    pose: 'explain' as const,
    side: 'right' as const,
  };

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('keeps card and mascot clear of close-up anatomy and <= 25% area in %s', (label, layout) => {
    const closeUpAnatomy: Box =
      label === '9:16'
        ? {left: 80, top: 760, width: 920, height: 600}
        : {left: 200, top: 680, width: 1520, height: 380};

    const geom = computeTakeawayGeometry(
      layout,
      'Chỉ số tăng cần đối chiếu lâm sàng',
      true,
      closeUpAnatomy,
      'right',
    );
    const html = renderWithLayout(
      <TakeawayCard
        shot={shot}
        layout={layout}
        assets={revisionAssets}
        text="Chỉ số tăng cần đối chiếu lâm sàng"
        claimIds={['C03']}
        tag="Chốt"
        mascot={mascot}
        anatomyExclusionBox={closeUpAnatomy}
        frame={30}
      />,
      layout,
    );

    expect(html).toContain('data-r5-component="TakeawayCard"');
    expect(geom.wordCount).toBeLessThanOrEqual(R5_MAX_TAKEAWAY_WORDS);
    expect(geom.mascotAreaRatio).toBeLessThanOrEqual(R5_MAX_MASCOT_AREA_RATIO);
    expect(boxesIntersect(geom.cardBox, closeUpAnatomy)).toBe(false);
    if (geom.mascotBox) {
      expect(boxesIntersect(geom.mascotBox, closeUpAnatomy)).toBe(false);
    }
    if (label === '9:16') {
      assertClearsPortraitCaptions(geom.cardBox, layout);
      if (geom.mascotBox) {
        assertClearsPortraitCaptions(geom.mascotBox, layout);
      }
    } else {
      expect(html).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });

  it('is immediately readable at frame 0 (opacity >= 0.9, never 0.01)', () => {
    const html = renderWithLayout(
      <TakeawayCard
        shot={shot}
        layout={LAYOUTS.youtube_long}
        assets={revisionAssets}
        text="Nuốt cơm khi hóc xương rất nguy hiểm"
        claimIds={['C01']}
        tag="Chốt"
        mascot={mascot}
        frame={shot.start_frame}
      />,
      LAYOUTS.youtube_long,
    );
    const opacities = [...html.matchAll(/opacity:([0-9.]+)/g)].map((m) => Number(m[1]));
    expect(opacities.length).toBeGreaterThanOrEqual(2);
    for (const op of opacities) {
      expect(op).toBeGreaterThanOrEqual(0.9);
    }
    expect(html).not.toContain('opacity:0.01');
  });

  it('rejects takeaway copy exceeding R5_MAX_TAKEAWAY_WORDS (8 words)', () => {
    expect(() =>
      renderWithLayout(
        <TakeawayCard
          shot={shot}
          layout={LAYOUTS.youtube_long}
          assets={revisionAssets}
          text="Một hai ba bốn năm sáu bảy tám chín"
          claimIds={['C03']}
          frame={10}
        />,
        LAYOUTS.youtube_long,
      ),
    ).toThrow(/1\.\.8 words/);
  });

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)(
    'renders scene mascot (even outside shot.asset_paths) and stageVisual at frame 0 with readable opacity in %s',
    (label, layout) => {
      const hookShot = makeShot({
        id: 'SH-S01-HOOK',
        component: 'TakeawayCard',
        asset_paths: [],
        start_frame: 0,
        end_frame: 180,
      });
      const cautionMascot = {
        assetPath: 'assets/brand/caution.png',
        pose: 'caution' as const,
        side: 'right' as const,
      };
      const stageVisual = {
        assetPath: 'assets/illustrations/dining-table-rice.png',
        alt: 'Bữa cơm tối',
      };
      const geom = computeTakeawayGeometry(
        layout,
        'Nuốt cơm khi hóc xương có an toàn?',
        true,
        null,
        'right',
        true,
      );
      const html = renderWithLayout(
        <TakeawayCard
          shot={hookShot}
          layout={layout}
          assets={[]}
          text="Nuốt cơm khi hóc xương có an toàn?"
          claimIds={['C01']}
          tag="Câu hỏi"
          mascot={cautionMascot}
          stageVisual={stageVisual}
          frame={0}
        />,
        layout,
      );

      expect(geom.stageVisualBox).not.toBeNull();
      expect(geom.mascotBox).not.toBeNull();
      expect(geom.placement).toBe('bottom');
      expect(html).toContain('data-takeaway-stage-visual="true"');
      expect(html).toContain('static://assets/illustrations/dining-table-rice.png');
      expect(html).toContain('data-takeaway-mascot="true"');
      expect(html).toContain('static://assets/brand/caution.png');

      const opacities = [...html.matchAll(/opacity:([0-9.]+)/g)].map((m) => Number(m[1]));
      expect(opacities.length).toBeGreaterThanOrEqual(3);
      for (const op of opacities) {
        expect(op).toBeGreaterThanOrEqual(0.9);
      }

      if (label === '9:16') {
        assertClearsPortraitCaptions(geom.cardBox, layout);
        assertClearsPortraitCaptions(geom.stageVisualBox!, layout);
        assertClearsPortraitCaptions(geom.mascotBox!, layout);
      }
    },
  );

  it('rejects path-traversal or blank mascot/stageVisual paths and centers standalone hook cards', () => {
    const standaloneShot = makeShot({
      id: 'SH-STANDALONE',
      component: 'TakeawayCard',
      asset_paths: [],
      start_frame: 0,
      end_frame: 180,
    });
    const html = renderWithLayout(
      <TakeawayCard
        shot={standaloneShot}
        layout={LAYOUTS.youtube_long}
        assets={[]}
        text="Nuốt cơm có đẩy được xương cá?"
        claimIds={['C01']}
        tag="Câu hỏi"
        mascot={{assetPath: '../secret.png', pose: 'caution'}}
        stageVisual={{assetPath: '   '}}
        frame={0}
      />,
      LAYOUTS.youtube_long,
    );
    expect(html).not.toContain('data-takeaway-mascot="true"');
    expect(html).not.toContain('data-takeaway-stage-visual="true"');
    expect(html).toContain('data-placement="top"');

    const landscapeGeom = computeTakeawayGeometry(
      LAYOUTS.youtube_long,
      'Nuốt cơm có đẩy được xương cá?',
      false,
      null,
      'right',
      false,
    );
    expect(landscapeGeom.cardBox.top).toBeLessThan(LAYOUTS.youtube_long.frame.height * 0.5);
    expect(landscapeGeom.cardBox.top).toBeGreaterThan(200);

    const portraitGeom = computeTakeawayGeometry(
      LAYOUTS.vertical_clip,
      'Nuốt cơm có đẩy được xương cá?',
      true,
      null,
      'right',
      false,
    );
    assertClearsPortraitCaptions(portraitGeom.cardBox, LAYOUTS.vertical_clip);
    if (portraitGeom.mascotBox) {
      assertClearsPortraitCaptions(portraitGeom.mascotBox, LAYOUTS.vertical_clip);
    }
  });

  it('centers standalone 9:16 TakeawayCard and mascot symmetrically within the portrait content box', () => {
    const layout = LAYOUTS.vertical_clip;
    const contentTop = 168;
    const contentBottom = shortsCaptionSafeBox(layout, false).top - 24;

    const withMascot = computeTakeawayGeometry(
      layout,
      'Ăn kiêng chưa phải cách chữa ung thư.',
      true,
      null,
      'right',
      false,
    );
    expect(withMascot.cardBox.height).toBeGreaterThanOrEqual(280);
    expect(withMascot.mascotBox).not.toBeNull();
    expect(boxesIntersect(withMascot.cardBox, withMascot.mascotBox!)).toBe(false);
    expect(withMascot.mascotAreaRatio).toBeLessThanOrEqual(R5_MAX_MASCOT_AREA_RATIO);
    expect(withMascot.mascotBox!.width / layout.frame.width).toBeLessThanOrEqual(0.28);
    assertClearsPortraitCaptions(withMascot.cardBox, layout);
    assertClearsPortraitCaptions(withMascot.mascotBox!, layout);

    const groupTop = withMascot.cardBox.top;
    const groupBottom = withMascot.mascotBox!.top + withMascot.mascotBox!.height;
    const topSpace = groupTop - contentTop;
    const bottomSpace = contentBottom - groupBottom;
    expect(topSpace).toBeGreaterThanOrEqual(0);
    expect(bottomSpace).toBeGreaterThanOrEqual(0);
    expect(Math.abs(topSpace - bottomSpace)).toBeLessThanOrEqual(4);

    // Mascot horizontally centered in standalone 9:16.
    const mascotCenter = withMascot.mascotBox!.left + withMascot.mascotBox!.width / 2;
    expect(Math.abs(mascotCenter - layout.frame.width / 2)).toBeLessThanOrEqual(2);

    // Without mascot, card itself is vertically centered.
    const cardOnly = computeTakeawayGeometry(
      layout,
      'Ăn kiêng chưa phải cách chữa ung thư.',
      false,
      null,
      'right',
      false,
    );
    const cardTopSpace = cardOnly.cardBox.top - contentTop;
    const cardBottomSpace = contentBottom - (cardOnly.cardBox.top + cardOnly.cardBox.height);
    expect(Math.abs(cardTopSpace - cardBottomSpace)).toBeLessThanOrEqual(4);

    const html = renderWithLayout(
      <TakeawayCard
        shot={shot}
        layout={layout}
        assets={revisionAssets}
        text="Ăn kiêng chưa phải cách chữa ung thư."
        claimIds={['C01']}
        tag="Chốt"
        mascot={mascot}
        frame={15}
      />,
      layout,
    );
    expect(html).toContain('font-size:52px');
  });
});

describe('VnLabSheet', () => {
  const shot = makeShot({component: 'VnLabSheet'});

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('renders 4 columns, H flag, and em-dash for empty cells in %s', (label, layout) => {
    const geom = computeVnLabSheetGeometry(layout);
    const html = renderWithLayout(
      <VnLabSheet
        shot={shot}
        layout={layout}
        title="Bảng xét nghiệm mẫu"
        rows={[
          {id: 'r1', analyte: 'Chỉ số X', result: null, unit: 'U/L', referenceRange: '', flag: 'H', claimIds: ['C04']},
          {id: 'r2', analyte: 'Chỉ số Y', result: undefined, unit: null, referenceRange: null, claimIds: ['C05']},
        ]}
        frame={20}
      />,
      layout,
    );

    for (const col of VN_LAB_COLUMNS) {
      expect(html).toContain(col);
    }
    expect(html).toContain('data-lab-flag="H"');
    expect(html).toContain(VN_LAB_EMPTY_CELL);
    // Must never hardcode ALT/AST/Glucose/Creatinine.
    expect(html).not.toContain('ALT');
    expect(html).not.toContain('AST');
    expect(html).not.toContain('Glucose');
    expect(html).not.toContain('Creatinine');

    if (label === '9:16') {
      assertClearsPortraitCaptions(geom.sheetBox, layout);
    } else {
      expect(html).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });
});

describe('ReferenceDistribution', () => {
  const shot = makeShot({component: 'ReferenceDistribution'});
  // Intentionally right-skewed points to verify non-Gaussian data rendering.
  const skewedPoints = [
    {x: 0.0, y: 0.05},
    {x: 0.2, y: 0.85},
    {x: 0.4, y: 0.95},
    {x: 0.65, y: 0.45},
    {x: 0.85, y: 0.15},
    {x: 1.0, y: 0.04},
  ];

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('renders prop curve with illustrative badge and clears captions in %s', (label, layout) => {
    const geom = computeDistributionGeometry(layout, true);
    const html = renderWithLayout(
      <ReferenceDistribution
        shot={shot}
        layout={layout}
        title="Khoảng tham chiếu quần thể"
        points={skewedPoints}
        bands={[
          {id: 'b-main', label: 'Vùng tham chiếu', startX: 0.1, endX: 0.85, tone: 'teal', claimIds: ['C06']},
          {id: 'b-tail', label: 'Đuôi ngoài', startX: 0.85, endX: 1.0, tone: 'yellow', claimIds: ['C06']},
        ]}
        markers={[{id: 'm1', label: 'Mốc A', x: 0.85, tone: 'alert', claimIds: ['C06']}]}
        cohort={{total: 10, outsideCount: 1, caption: 'Nhóm minh họa', claimIds: ['C06']}}
        frame={40}
      />,
      layout,
    );

    expect(html).toContain('data-r5-component="ReferenceDistribution"');
    expect(html).toContain('data-illustration-label="true"');
    expect(html.toLowerCase()).toContain('minh họa');
    expect(html).toContain('không mặc định mọi chỉ số đều phân phối chuẩn');
    expect(html).toContain('Mốc A');
    expect(html).not.toContain('29–33');
    expect(html).not.toContain('19–25');

    if (label === '9:16') {
      assertClearsPortraitCaptions(geom.badgeBox, layout);
      assertClearsPortraitCaptions(geom.plotBox, layout);
      assertClearsPortraitCaptions(geom.noteBox, layout);
      if (geom.cohortBox) {
        assertClearsPortraitCaptions(geom.cohortBox, layout);
      }
    } else {
      expect(html).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });
});

describe('CreditCard', () => {
  const usedAssets: R5RevisionAsset[] = [
    {path: 'assets/a1.svg', name: 'Hình 1', author: 'Tác giả 1', repository: 'Kho 1', license: 'CC BY 4.0'},
    {path: 'assets/a2.svg', name: 'Hình 2', author: 'Tác giả 2', repository: 'Kho 2', license: 'Public Domain'},
    {path: 'assets/a3.svg', name: 'Hình 3', author: 'Tác giả 3', license: 'CC0'},
    {path: 'assets/a4.svg', name: 'Hình 4', author: 'Tác giả 4', license: 'CC BY 4.0'},
    {path: 'assets/a5.svg', name: 'Hình 5', author: 'Tác giả 5', license: 'Public Domain'},
  ];

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('lists only passed-in assets, paginates within <= 6s D1 budget in %s', (label, layout) => {
    const shot = makeShot({
      component: 'CreditCard',
      kind: 'credit',
      start_frame: 0,
      end_frame: 600,
    });
    const page0 = computeCreditPagination({
      shot,
      layout,
      assets: usedAssets,
      pageDurationFrames: 300, // intentionally > 180 to verify cap
      frame: 10,
    });
    const page1 = computeCreditPagination({
      shot,
      layout,
      assets: usedAssets,
      pageDurationFrames: 300,
      frame: CREDIT_MAX_PAGE_FRAMES + 5,
    });

    expect(page0.pageDurationFrames).toBeLessThanOrEqual(CREDIT_MAX_PAGE_FRAMES);
    expect(page0.pageDurationSeconds).toBeLessThanOrEqual(CREDIT_MAX_PAGE_SECONDS);
    expect(page0.totalPages).toBe(2);
    expect(page0.currentPageIndex).toBe(0);
    expect(page1.currentPageIndex).toBe(1);

    const html0 = renderWithLayout(
      <CreditCard shot={shot} layout={layout} assets={usedAssets} frame={10} />,
      layout,
    );
    const html1 = renderWithLayout(
      <CreditCard shot={shot} layout={layout} assets={usedAssets} frame={CREDIT_MAX_PAGE_FRAMES + 5} />,
      layout,
    );

    expect(html0).toContain('Hình 1');
    expect(html0).toContain('Tác giả 1 (Kho 1) · CC BY 4.0');
    expect(html0).not.toContain('Hình 5');
    expect(html1).toContain('Hình 5');
    // Must not contain hardcoded proto credits.
    expect(html0).not.toContain('NIAID');
    expect(html0).not.toContain('Servier');
    expect(html0).not.toContain('Reactome');

    if (label === '9:16') {
      assertClearsPortraitCaptions(page0.cardBox, layout);
    } else {
      expect(html0).not.toContain('aria-label="Phụ đề đang đọc"');
    }
  });
});

describe('determinism across all R5 components', () => {
  it('produces identical markup and geometry for identical props', () => {
    const shot = makeShot();
    const layout = LAYOUTS.youtube_long;
    const tiers: ScaleTier[] = [
      {id: 'body', label: 'Cơ thể'},
      {id: 'organ', label: 'Cơ quan'},
    ];
    const renderAll = () => [
      renderWithLayout(<ScaleChain shot={shot} layout={layout} tiers={tiers} frame={42} />, layout),
      renderWithLayout(
        <ZoomChain
          shot={shot}
          layout={layout}
          assets={revisionAssets}
          fromAnchor={{tierId: 'body', x: 0.3, y: 0.4}}
          toAnchor={{tierId: 'organ', x: 0.6, y: 0.5}}
          landmarks={[{id: 'l1', label: 'Mốc 1', x: 0.4, y: 0.4, claimIds: ['C01']}]}
          frame={42}
        />,
        layout,
      ),
      renderWithLayout(
        <TakeawayCard
          shot={shot}
          layout={layout}
          assets={revisionAssets}
          text="Câu chốt ngắn gọn rõ ràng"
          claimIds={['C01']}
          frame={42}
        />,
        layout,
      ),
      renderWithLayout(
        <VnLabSheet
          shot={shot}
          layout={layout}
          title="Phiếu mẫu"
          rows={[{id: 'r1', analyte: 'Mục A', result: null, unit: 'U/L', referenceRange: null, flag: 'H', claimIds: ['C01']}]}
          frame={42}
        />,
        layout,
      ),
      renderWithLayout(
        <ReferenceDistribution
          shot={shot}
          layout={layout}
          title="Phân bố mẫu"
          points={[{x: 0, y: 0.1}, {x: 0.5, y: 0.9}, {x: 1, y: 0.1}]}
          bands={[{id: 'b1', label: 'Chính', startX: 0.2, endX: 0.8, tone: 'teal', claimIds: ['C01']}]}
          frame={42}
        />,
        layout,
      ),
      renderWithLayout(
        <CreditCard shot={shot} layout={layout} assets={revisionAssets.slice(0, 1)} frame={42} />,
        layout,
      ),
      renderWithLayout(
        <StoryShot
          shot={makeShot({component: 'StoryShot', kind: 'story', tier: null, actions: [], text_windows: []})}
          layout={layout}
          assets={revisionAssets}
          frame={42}
        />,
        layout,
      ),
    ];

    expect(renderAll()).toEqual(renderAll());
  });
});

describe('StoryShot', () => {
  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('renders licensed asset with frame-driven push-in/pan and no text in %s', (label, layout) => {
    const shot = makeShot({
      id: 'SH-STORY-ASSET',
      kind: 'story',
      tier: null,
      component: 'StoryShot',
      asset_paths: ['assets/medanim/sample-organ.svg'],
      actions: [],
      text_windows: [],
    });
    const earlyGeom = computeStoryShotGeometry({shot, layout, assets: revisionAssets, frame: 10});
    const lateGeom = computeStoryShotGeometry({shot, layout, assets: revisionAssets, frame: 200});
    const html = renderWithLayout(
      <StoryShot shot={shot} layout={layout} assets={revisionAssets} frame={60} />,
      layout,
    );

    expect(earlyGeom.mode).toBe('asset');
    expect(lateGeom.motion.scale).toBeGreaterThan(earlyGeom.motion.scale);
    expect(lateGeom.motion.tx).not.toBe(earlyGeom.motion.tx);
    expect(html).toContain('data-r5-component="StoryShot"');
    expect(html).toContain(`data-layout="${label}"`);
    expect(html).toContain('data-story-mode="asset"');
    expect(html).toContain('static://assets/medanim/sample-organ.svg');
    expect(html).not.toContain('data-story-label=');
    expect(html).not.toContain('data-story-mascot=');

    if (label === '9:16') {
      assertClearsPortraitCaptions(earlyGeom.stageBox, layout);
    }
  });

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)('falls back to scene mascot with gentle breathing/tilt when no asset is present in %s', (label, layout) => {
    const shot = makeShot({
      id: 'SH-STORY-MASCOT',
      kind: 'story',
      tier: null,
      component: 'StoryShot',
      asset_paths: [],
      actions: [],
      text_windows: [],
    });
    const mascot = {assetPath: 'assets/brand/mascot/explain.png', pose: 'explain' as const};
    const geomA = computeStoryShotGeometry({shot, layout, assets: [], mascot, frame: 5});
    const geomB = computeStoryShotGeometry({shot, layout, assets: [], mascot, frame: 25});
    const html = renderWithLayout(
      <StoryShot shot={shot} layout={layout} assets={[]} mascot={mascot} frame={25} />,
      layout,
    );

    expect(geomA.mode).toBe('mascot');
    expect(geomA.mascotBox).not.toBeNull();
    expect(geomB.motion.ty).not.toBe(geomA.motion.ty);
    expect(geomB.motion.rotateDeg).not.toBe(geomA.motion.rotateDeg);
    expect(html).toContain('data-story-mode="mascot"');
    expect(html).toContain('data-story-mascot="true"');
    expect(html).toContain('static://assets/brand/mascot/explain.png');

    if (label === '9:16' && geomA.mascotBox) {
      assertClearsPortraitCaptions(geomA.mascotBox, layout);
    }
  });

  it('renders optional label text_windows only and throws when neither asset nor mascot exists', () => {
    const withLabel = makeShot({
      id: 'SH-STORY-LABEL',
      kind: 'story',
      tier: null,
      component: 'StoryShot',
      asset_paths: ['assets/medanim/sample-organ.svg'],
      actions: [],
      text_windows: [
        {kind: 'label', text: 'Bữa ăn tối', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 120},
        {kind: 'takeaway', text: 'Không vẽ chữ này', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 120},
      ],
    });
    const html = renderWithLayout(
      <StoryShot shot={withLabel} layout={LAYOUTS.youtube_long} assets={revisionAssets} frame={30} />,
      LAYOUTS.youtube_long,
    );
    expect(html).toContain('Bữa ăn tối');
    expect(html).not.toContain('Không vẽ chữ này');

    const emptyShot = makeShot({
      id: 'SH-STORY-EMPTY',
      kind: 'story',
      tier: null,
      component: 'StoryShot',
      asset_paths: [],
      actions: [],
      text_windows: [],
    });
    expect(() =>
      renderWithLayout(
        <StoryShot shot={emptyShot} layout={LAYOUTS.youtube_long} assets={[]} mascot={null} frame={15} />,
        LAYOUTS.youtube_long,
      ),
    ).toThrow(/SH-STORY-EMPTY.*licensed asset or a scene mascot/i);

    // Brand asset alone must NOT bypass fail-closed asset/mascot validation.
    expect(() =>
      renderWithLayout(
        <StoryShot
          shot={emptyShot}
          layout={LAYOUTS.youtube_long}
          assets={[]}
          mascot={null}
          brandAsset={{assetPath: 'assets/brand/pyh-logo.svg'}}
          frame={15}
        />,
        LAYOUTS.youtube_long,
      ),
    ).toThrow(/SH-STORY-EMPTY.*licensed asset or a scene mascot/i);
  });

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)(
    'renders declared brand asset alongside mascot and optional credit window in %s',
    (label, layout) => {
      const outroShot = makeShot({
        id: 'SH-BRAND-OUTRO',
        kind: 'story',
        tier: null,
        component: 'StoryShot',
        asset_paths: [],
        actions: [],
        text_windows: [
          {
            kind: 'credit',
            text: 'Protect Your Health · Y học dự phòng',
            claim_ids: [],
            exception_reason: null,
            start_frame: 0,
            end_frame: 180,
          },
        ],
      });
      const mascot = {assetPath: 'assets/brand/mascot/welcome.png', pose: 'welcome' as const};
      const brandAsset = {assetPath: 'assets/brand/pyh-logo.svg'};
      const geom = computeStoryShotGeometry({
        shot: outroShot,
        layout,
        assets: [],
        mascot,
        brandAsset,
        frame: 30,
      });
      const html = renderWithLayout(
        <StoryShot
          shot={outroShot}
          layout={layout}
          assets={[]}
          mascot={mascot}
          brandAsset={brandAsset}
          frame={30}
        />,
        layout,
      );

      expect(geom.brandBox).not.toBeNull();
      expect(geom.mascotBox).not.toBeNull();
      expect(geom.creditBox).not.toBeNull();
      expect(html).toContain('data-story-brand-logo="true"');
      expect(html).toContain('static://assets/brand/pyh-logo.svg');
      expect(html).toContain('data-story-mascot="true"');
      expect(html).toContain('data-story-credit="true"');
      expect(html).toContain('Protect Your Health · Y học dự phòng');

      if (label === '9:16') {
        assertClearsPortraitCaptions(geom.brandBox!, layout);
        assertClearsPortraitCaptions(geom.mascotBox!, layout);
        assertClearsPortraitCaptions(geom.creditBox!.box, layout);
      }
    },
  );

  it.each([
    ['16:9', LAYOUTS.youtube_long],
    ['9:16', LAYOUTS.vertical_clip],
  ] as const)(
    'renders declared sceneVisual with push-in/pan motion and optional mascot badge when shot.asset_paths is empty in %s',
    (label, layout) => {
      const storyShot = makeShot({
        id: 'SH-STORY-VISUAL',
        kind: 'story',
        tier: null,
        component: 'StoryShot',
        asset_paths: [],
        actions: [],
        text_windows: [],
      });
      const sceneVisual = {assetPath: 'assets/illustrations/dining-table-rice.png'};
      const mascot = {assetPath: 'assets/brand/caution.png', pose: 'caution' as const};
      const earlyGeom = computeStoryShotGeometry({
        shot: storyShot,
        layout,
        assets: [],
        sceneVisual,
        mascot,
        frame: 10,
      });
      const lateGeom = computeStoryShotGeometry({
        shot: storyShot,
        layout,
        assets: [],
        sceneVisual,
        mascot,
        frame: 200,
      });
      const html = renderWithLayout(
        <StoryShot
          shot={storyShot}
          layout={layout}
          assets={[]}
          sceneVisual={sceneVisual}
          mascot={mascot}
          frame={30}
        />,
        layout,
      );

      expect(earlyGeom.mode).toBe('asset');
      expect(earlyGeom.isSceneVisual).toBe(true);
      expect(earlyGeom.mascotBox).not.toBeNull();
      expect(lateGeom.motion.scale).toBeGreaterThan(earlyGeom.motion.scale);
      expect(lateGeom.motion.tx).not.toBe(earlyGeom.motion.tx);
      expect(html).toContain('data-story-mode="asset"');
      expect(html).toContain('data-story-scene-visual="true"');
      expect(html).toContain('static://assets/illustrations/dining-table-rice.png');
      expect(html).toContain('data-story-mascot="true"');
      expect(html).toContain('data-story-mascot-badge="true"');
      expect(html).toContain('static://assets/brand/caution.png');

      if (label === '9:16') {
        assertClearsPortraitCaptions(earlyGeom.stageBox, layout);
        assertClearsPortraitCaptions(earlyGeom.mascotBox!, layout);
      }

      // Invalid traversal/blank sceneVisual must still fail closed when no asset/mascot exists.
      expect(() =>
        renderWithLayout(
          <StoryShot
            shot={storyShot}
            layout={layout}
            assets={[]}
            sceneVisual={{assetPath: '../escape.png'}}
            mascot={null}
            frame={15}
          />,
          layout,
        ),
      ).toThrow(/SH-STORY-VISUAL.*licensed asset or a scene mascot/i);
    },
  );
});
