// @ts-expect-error @types/node is not installed
import {existsSync, readFileSync} from 'fs';
import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {collectVideoCreditAssets} from '../HealthVideo';
import {LAYOUTS, LayoutContext, type FrameLayout} from '../layout';
import {computeScaleChainAnatomyState} from '../components/r5/ScaleChain';
import {
  parseRenderInput,
  R5_COMPONENT_IDS,
  RenderInputSchema,
  ResolvedR5ShotSchema,
  type ResolvedR5Shot,
  type Scene,
} from '../types';
import {
  computeCreditMinDurationFrames,
  CREDIT_MAX_READ_SECONDS,
  CREDIT_MIN_READ_SECONDS,
} from '../components/r5/CreditCard';
import {
  computeIntraSceneSuppressedMap,
  computeR5BrandOutroWindow,
  computeRepeatedIllustrationMap,
  R5_BRAND_OUTRO_CHANNEL_NAME,
  R5_BRAND_OUTRO_DISCLAIMER,
  R5_BRAND_OUTRO_MIN_HOLD_FRAMES,
  R5_COMPONENT_REGISTRY,
  R5_SHOT_CROSSFADE_FRAMES,
  R5ShotScene,
  rebalanceCreditCardShots,
  resolveActiveR5Shot,
  selectScaleChainPresentation,
  type R5ComponentId,
} from './R5ShotScene';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 15,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080, durationInFrames: 180}),
}));

const WORDS = [
  {text: 'Men', start_frame: 0, end_frame: 15},
  {text: 'gan', start_frame: 15, end_frame: 30},
  {text: 'trong', start_frame: 30, end_frame: 45},
  {text: 'máu', start_frame: 45, end_frame: 60},
];

const makeShotForComponent = (
  component: R5ComponentId,
  overrides: Partial<ResolvedR5Shot> = {},
): ResolvedR5Shot => {
  const base = {
    id: `SH-${component}`,
    kind: (component === 'CreditCard'
      ? 'credit'
      : component === 'TakeawayCard'
        ? 'recap'
        : component === 'VnLabSheet' || component === 'StoryShot' || component === 'MythOpener'
          ? 'story'
          : 'mechanism') as ResolvedR5Shot['kind'],
    tier: component === 'CreditCard' || component === 'StoryShot' || component === 'MythOpener' ? null : 'organ',
    component,
    asset_paths:
      component === 'MythOpener'
        ? []
        : component === 'TakeawayCard'
        ? ['assets/brand/mascot/explain.png']
        : component === 'R5LiverLeakSignature'
          ? [
              'assets/medanim/hepatocyte.svg',
              'assets/medanim/blood-vessel.svg',
              'assets/medanim/blood-vial.svg',
            ]
          : ['assets/medanim/sample-organ.svg'],
    question_ids: ['Q1'],
    start_frame: 0,
    end_frame: 180,
    actions:
      component === 'R5LiverLeakSignature'
        ? [
            {
              actor: 'enzyme',
              compartment: 'intracellular',
              change: 'normal retention',
              outcome: 'stays inside cell',
              start_frame: 0,
              end_frame: 60,
            },
            {
              actor: 'membrane',
              compartment: 'membrane',
              change: 'permeability increase',
              outcome: 'barrier opens',
              start_frame: 60,
              end_frame: 120,
            },
            {
              actor: 'enzyme',
              compartment: 'bloodstream',
              change: 'release into blood',
              outcome: 'detected in lab sample',
              start_frame: 120,
              end_frame: 180,
            },
          ]
        : [
            {
              actor: 'marker',
              compartment: 'Vùng định vị A',
              change: 'highlight',
              outcome: 'localized',
              start_frame: 0,
              end_frame: 180,
            },
          ],
    text_windows:
      component === 'ScaleChain'
        ? [
            {
              kind: 'scale_bar' as const,
              text: 'Cơ thể → Cơ quan → Tế bào',
              claim_ids: ['C01'],
              start_frame: 0,
              end_frame: 180,
            },
          ]
        : component === 'ZoomChain'
          ? [
              {
                kind: 'label' as const,
                text: 'Vùng định vị A',
                claim_ids: ['C01'],
                start_frame: 0,
                end_frame: 180,
              },
            ]
          : component === 'TakeawayCard'
            ? [
                {
                  kind: 'takeaway' as const,
                  text: 'Men gan phản ánh tổn thương tế bào',
                  claim_ids: ['C01'],
                  start_frame: 0,
                  end_frame: 180,
                },
              ]
            : component === 'VnLabSheet'
              ? [
                  {
                    kind: 'lab_sheet' as const,
                    text: 'ALT | 240 | U/L | < 40 | H',
                    claim_ids: ['C01'],
                    start_frame: 0,
                    end_frame: 180,
                  },
                ]
              : component === 'ReferenceDistribution'
                ? [
                    {
                      kind: 'label' as const,
                      text: 'Khoảng tham chiếu',
                      claim_ids: ['C01'],
                      start_frame: 0,
                      end_frame: 180,
                    },
                  ]
                : component === 'CreditCard'
                  ? [
                      {
                        kind: 'credit' as const,
                        text: 'Kho A · CC BY 4.0',
                        claim_ids: [],
                        start_frame: 0,
                        end_frame: 180,
                      },
                    ]
                  : component === 'StoryShot'
                    ? []
                    : component === 'MythOpener'
                      ? [
                          {
                            kind: 'label' as const,
                            text: 'Nuốt than vào là hút sạch độc trong người',
                            claim_ids: [],
                            start_frame: 0,
                            end_frame: 180,
                          },
                        ]
                      : [
                        {
                          kind: 'label' as const,
                          text: 'Tế bào gan',
                          claim_ids: ['C01'],
                          start_frame: 0,
                          end_frame: 90,
                        },
                      ],
  };

  return ResolvedR5ShotSchema.parse({...base, ...overrides});
};

const makeScene = (shots: ResolvedR5Shot[], extra: Partial<Scene> = {}): Scene => ({
  id: 'S01',
  start_frame: 0,
  duration_frames: 180,
  narration: 'Men gan trong máu.',
  words: WORDS,
  visual: 'whiteboard',
  visual_assets: [{path: 'assets/brand/mascot/explain.png', role: 'mascot', pose: 'explain'}],
  resolved_shots: shots,
  ...extra,
});

const renderScene = (scene: Scene, layout: FrameLayout, frame = 15): string =>
  renderToStaticMarkup(
    <LayoutContext.Provider value={layout}>
      <R5ShotScene scene={scene} frame={frame} assets={scene.resolved_shots?.flatMap(s => s.asset_paths).filter((p, i, all) => all.indexOf(p) === i).map((path, i) => ({
        id: `fixture-${i}`, path, title: 'Synthetic organ', author: 'Fixture author', repository: 'servier',
        license: 'CC BY 4.0', license_url: 'https://creativecommons.org/licenses/by/4.0/',
        source_page: 'https://smart.servier.com/smart_image/cell/', sha256: 'a'.repeat(64),
      }))} />
    </LayoutContext.Provider>,
  );

describe('R5ShotScene registry routing and caption policy', () => {
  it('fails closed on absent asset provenance and missing license', () => {
    const scene = makeScene([makeShotForComponent('ZoomChain')]);
    expect(() => renderToStaticMarkup(<R5ShotScene scene={scene} frame={15} />))
      .toThrow(/SH-ZoomChain.*sample-organ.svg.*metadata/i);
    expect(() => renderToStaticMarkup(<R5ShotScene scene={scene} frame={15}
      assets={[{path: 'assets/medanim/sample-organ.svg', author: 'Fixture author', license: ''}]} />))
      .toThrow(/SH-ZoomChain.*sample-organ.svg.*license/i);
  });
  it('registers every R5_COMPONENT_IDS member with no extras', () => {
    expect(Object.keys(R5_COMPONENT_REGISTRY).sort()).toEqual([...R5_COMPONENT_IDS].sort());
  });

  it.each(R5_COMPONENT_IDS)(
    'routes %s with no captions in 16:9, captions in 9:16 (even with mascot), and distinct format markup',
    (component) => {
      const scene = makeScene([makeShotForComponent(component)]);
      const landscape = renderScene(scene, LAYOUTS.youtube_long, 20);
      const portrait = renderScene(scene, LAYOUTS.vertical_clip, 20);

      expect(landscape).toContain(`data-r5-component="${component}"`);
      expect(landscape).toContain('data-layout="16:9"');
      expect(landscape).not.toContain('aria-label="Phụ đề đang đọc"');
      expect(landscape).not.toContain('data-mechanism-caption-band');

      expect(portrait).toContain(`data-r5-component="${component}"`);
      expect(portrait).toContain('data-layout="9:16"');
      expect(portrait).toContain('aria-label="Phụ đề đang đọc"');

      // Format markup must differ between 16:9 and 9:16.
      expect(landscape).not.toBe(portrait);
      // Word timings must remain intact on the scene.
      expect(scene.words).toEqual(WORDS);
    },
  );

  it.each(['story', 'mechanism', 'recap', 'credit'] as const)(
    'enforces 16:9 no-caption and 9:16 caption policy for shot kind=%s',
    (kind) => {
      const shot = makeShotForComponent('TakeawayCard', {kind});
      const scene = makeScene([shot]);
      const landscape = renderScene(scene, LAYOUTS.youtube_long, 20);
      const portrait = renderScene(scene, LAYOUTS.vertical_clip, 20);

      expect(landscape).toContain(`data-shot-kind="${kind}"`);
      expect(landscape).not.toContain('aria-label="Phụ đề đang đọc"');
      expect(portrait).toContain(`data-shot-kind="${kind}"`);
      expect(portrait).toContain('aria-label="Phụ đề đang đọc"');
    },
  );

  it('renders a single primary viewpoint per shot and connects transitions via anchors', () => {
    const shot1 = makeShotForComponent('ZoomChain', {
      id: 'SH01',
      tier: 'body',
      start_frame: 0,
      end_frame: 90,
      actions: [
        {
          actor: 'organ',
          compartment: 'Vùng gan',
          change: 'locate',
          outcome: 'oriented',
          start_frame: 0,
          end_frame: 90,
        },
      ],
      text_windows: [
        {kind: 'label', text: 'Vùng gan', claim_ids: ['C01'], exception_reason: null, start_frame: 0, end_frame: 90},
      ],
    });
    const shot2 = makeShotForComponent('TakeawayCard', {
      id: 'SH02',
      tier: 'organ',
      start_frame: 90,
      end_frame: 180,
      actions: [],
      text_windows: [
        {kind: 'takeaway', text: 'Điểm chốt rõ ràng', claim_ids: ['C01'], exception_reason: null, start_frame: 90, end_frame: 180},
      ],
    });
    const scene = makeScene([shot1, shot2]);

    const early = renderScene(scene, LAYOUTS.youtube_long, 30);
    expect(early).toContain('data-active-shot="SH01"');
    expect(early).toContain('data-r5-component="ZoomChain"');
    expect(early).toContain('data-from-tier="body"');
    expect(early).toContain('data-to-tier="organ"');
    expect(early).not.toContain('data-r5-component="TakeawayCard"');

    const late = renderScene(scene, LAYOUTS.youtube_long, 120);
    expect(late).toContain('data-active-shot="SH02"');
    expect(late).toContain('data-r5-component="TakeawayCard"');
    expect(late).toContain('data-transition-anchor="body-&gt;organ"');
    expect(late).not.toContain('data-r5-component="ZoomChain"');
  });

  it('fails closed with scene and shot IDs on unknown component, missing data, or implicit tabs', () => {
    const badComponentShot = {
      ...makeShotForComponent('ScaleChain'),
      id: 'SH-BAD',
      component: 'FluxLegacyScene' as unknown as R5ComponentId,
    };
    expect(() =>
      renderScene(makeScene([badComponentShot], {id: 'S99'}), LAYOUTS.youtube_long),
    ).toThrow(/S99\/SH-BAD.*unknown R5 component/i);

    expect(() =>
      resolveActiveR5Shot(makeScene([], {id: 'S98'}), 0),
    ).toThrow(/S98.*missing resolved_shots/i);

    const missingLabRows = makeShotForComponent('VnLabSheet', {
      id: 'SH-EMPTY-LAB',
      text_windows: [],
    });
    expect(() =>
      renderScene(makeScene([missingLabRows], {id: 'S97'}), LAYOUTS.youtube_long),
    ).toThrow(/S97\/SH-EMPTY-LAB.*VnLabSheet/i);

    const actionOnlyDistribution = makeShotForComponent('ReferenceDistribution', {
      id: 'SH-ID-LABELS',
      text_windows: [],
    });
    expect(() =>
      renderScene(makeScene([actionOnlyDistribution], {id: 'S93'}), LAYOUTS.youtube_long),
    ).toThrow(/S93\/SH-ID-LABELS.*ReferenceDistribution requires text_windows/i);

    const missingLeakStages = makeShotForComponent('R5LiverLeakSignature', {
      id: 'SH-SHORT-LEAK',
      actions: [
        {
          actor: 'enzyme',
          compartment: 'cell',
          change: 'only one step',
          outcome: 'incomplete',
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    expect(() =>
      renderScene(makeScene([missingLeakStages], {id: 'S96'}), LAYOUTS.youtube_long),
    ).toThrow(/S96\/SH-SHORT-LEAK.*at least 3 resolved actions/i);

    const tabScene = makeScene([makeShotForComponent('TakeawayCard')], {
      id: 'S95',
      entrances: [{text: 'ALT\t240 U/L\t< 40', start_frame: 0}],
    });
    expect(() => renderScene(tabScene, LAYOUTS.youtube_long)).toThrow(/S95.*tab layout/i);
  });

  it('routes StoryShot with asset, with mascot-only fallback, and fails closed when neither exists', () => {
    expect(R5_COMPONENT_REGISTRY.StoryShot).toBeTypeOf('function');

    const assetShot = makeShotForComponent('StoryShot', {
      id: 'SH-STORY-A',
      asset_paths: ['assets/medanim/sample-organ.svg'],
      actions: [],
      text_windows: [],
    });
    const assetHtml = renderScene(makeScene([assetShot], {visual_assets: []}), LAYOUTS.youtube_long, 30);
    expect(assetHtml).toContain('data-r5-component="StoryShot"');
    expect(assetHtml).toContain('data-story-mode="asset"');

    const mascotOnlyShot = makeShotForComponent('StoryShot', {
      id: 'SH-STORY-M',
      asset_paths: [],
      actions: [],
      text_windows: [],
    });
    const mascotHtml = renderScene(makeScene([mascotOnlyShot]), LAYOUTS.vertical_clip, 30);
    expect(mascotHtml).toContain('data-r5-component="StoryShot"');
    expect(mascotHtml).toContain('data-story-mode="mascot"');
    expect(mascotHtml).toContain('aria-label="Phụ đề đang đọc"');

    expect(() =>
      renderScene(makeScene([mascotOnlyShot], {id: 'S94', visual_assets: []}), LAYOUTS.youtube_long, 30),
    ).toThrow(/S94\/SH-STORY-M.*StoryShot requires/i);
  });

  it('renders ScaleChain with scene.anatomy and updates across shot.actions cues', () => {
    const scaleShot = makeShotForComponent('ScaleChain', {
      id: 'SH-S05',
      tier: 'organ',
      asset_paths: [],
      actions: [
        {
          actor: 'bolus',
          compartment: 'esophagus',
          change: 'swallow',
          outcome: 'descend',
          start_frame: 0,
          end_frame: 90,
        },
        {
          actor: 'bone',
          compartment: 'aortic_arch',
          change: 'press',
          outcome: 'impacted',
          start_frame: 90,
          end_frame: 180,
        },
      ],
      text_windows: [
        {
          kind: 'scale_bar',
          text: 'Cơ thể → Thực quản → Thành thực quản',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    const scene = makeScene([scaleShot], {
      id: 'S05',
      visual: 'anatomy_animation',
      anatomy: {
        subject: 'esophagus_aortic_arch_impaction',
        state: 'diseased',
        severity: 0.85,
        motion: 'progressive',
      },
    });

    const cue0 = renderScene(scene, LAYOUTS.youtube_long, 20);
    const cue1 = renderScene(scene, LAYOUTS.youtube_long, 120);

    expect(cue0).toContain('data-r5-component="ScaleChain"');
    expect(cue0).toContain('data-scalechain-anatomy-stage="true"');
    expect(cue0).toContain('data-anatomy-subject="esophagus_aortic_arch_impaction"');
    expect(cue0).toContain('data-layer="esophagus-aortic-arch"');
    expect(cue0).toContain('data-active-action-index="0"');
    expect(cue1).toContain('data-active-action-index="1"');
    expect(cue0).not.toBe(cue1);
  });

  it('renders TakeawayCard at frame 0 with readable opacity >= 0.9', () => {
    const shot = makeShotForComponent('TakeawayCard', {
      id: 'SH-S01-HOOK',
      start_frame: 0,
      end_frame: 180,
    });
    const scene = makeScene([shot], {id: 'S01'});
    const frame0Html = renderScene(scene, LAYOUTS.youtube_long, 0);

    expect(frame0Html).toContain('data-r5-component="TakeawayCard"');
    expect(frame0Html).not.toContain('opacity:0.01');
    const opacities = [...frame0Html.matchAll(/opacity:([0-9.]+)/g)].map((m) => Number(m[1]));
    expect(opacities.length).toBeGreaterThanOrEqual(2);
    for (const op of opacities) {
      expect(op).toBeGreaterThanOrEqual(0.9);
    }
  });

  it('routes StoryShot brand_outro with declared brand asset alongside mascot and still fails closed without asset/mascot', () => {
    const outroShot = makeShotForComponent('StoryShot', {
      id: 'SH-S43-OUTRO',
      asset_paths: [],
      actions: [],
      text_windows: [
        {
          kind: 'credit',
          text: 'Protect Your Health',
          claim_ids: [],
          exception_reason: null,
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    const outroScene = makeScene([outroShot], {
      id: 'S43',
      visual: 'brand_outro',
      visual_assets: [
        {path: 'assets/brand/pyh-logo.svg', role: 'brand'},
        {path: 'assets/brand/mascot/welcome.png', role: 'mascot', pose: 'welcome'},
      ],
    });

    const outroHtml = renderScene(outroScene, LAYOUTS.youtube_long, 30);
    expect(outroHtml).toContain('data-r5-component="StoryShot"');
    expect(outroHtml).toContain('data-story-brand-logo="true"');
    expect(outroHtml).toContain('static://assets/brand/pyh-logo.svg');
    expect(outroHtml).toContain('data-story-mascot="true"');
    expect(outroHtml).not.toContain('data-story-credit="true"');

    // Brand asset alone without licensed asset or mascot must still fail closed.
    const brandOnlyScene = makeScene([outroShot], {
      id: 'S43-NO-MASCOT',
      visual: 'brand_outro',
      visual_assets: [{path: 'assets/brand/pyh-logo.svg', role: 'brand'}],
    });
    expect(() => renderScene(brandOnlyScene, LAYOUTS.youtube_long, 30)).toThrow(
      /S43-NO-MASCOT\/SH-S43-OUTRO.*StoryShot requires/i,
    );
  });

  it('routes TakeawayCard S01 with mascot and whiteboard stageVisual from scene.visual_assets at frame 0', () => {
    const hookShot = makeShotForComponent('TakeawayCard', {
      id: 'SH-S01-HOOK',
      asset_paths: [],
      start_frame: 0,
      end_frame: 180,
      text_windows: [
        {
          kind: 'question',
          text: 'Nuốt cơm khi hóc xương có an toàn?',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    const scene = makeScene([hookShot], {
      id: 'S01',
      visual_assets: [
        {path: 'assets/illustrations/dining-table-rice.png', role: 'whiteboard'},
        {path: 'assets/brand/caution.png', role: 'mascot', pose: 'caution'},
      ],
    });

    const html = renderScene(scene, LAYOUTS.youtube_long, 0);
    expect(html).toContain('data-r5-component="TakeawayCard"');
    expect(html).toContain('data-takeaway-stage-visual="true"');
    expect(html).toContain('static://assets/illustrations/dining-table-rice.png');
    expect(html).toContain('data-takeaway-mascot="true"');
    expect(html).toContain('static://assets/brand/caution.png');
    expect(html).not.toContain('opacity:0.01');
    const opacities = [...html.matchAll(/opacity:([0-9.]+)/g)].map((m) => Number(m[1]));
    expect(opacities.length).toBeGreaterThanOrEqual(3);
    for (const op of opacities) {
      expect(op).toBeGreaterThanOrEqual(0.9);
    }
  });

  it('routes StoryShot with scene.visual_assets whiteboard/illustration when shot.asset_paths is empty and fails closed when absent', () => {
    const storyShot = makeShotForComponent('StoryShot', {
      id: 'SH-S02-STORY',
      asset_paths: [],
      actions: [],
      text_windows: [],
    });

    const whiteboardOnlyScene = makeScene([storyShot], {
      id: 'S02',
      visual_assets: [{path: 'assets/illustrations/dining-table-rice.png', role: 'whiteboard'}],
    });
    const whiteboardHtml = renderScene(whiteboardOnlyScene, LAYOUTS.youtube_long, 30);
    expect(whiteboardHtml).toContain('data-r5-component="StoryShot"');
    expect(whiteboardHtml).toContain('data-story-mode="asset"');
    expect(whiteboardHtml).toContain('data-story-scene-visual="true"');
    expect(whiteboardHtml).toContain('static://assets/illustrations/dining-table-rice.png');

    const illustrationWithMascotScene = makeScene([storyShot], {
      id: 'S03',
      visual_assets: [
        {
          path: 'assets/illustrations/dining-table-rice.png',
          role: 'illustration' as unknown as 'whiteboard',
        },
        {path: 'assets/brand/caution.png', role: 'mascot', pose: 'caution'},
      ],
    });
    const illustrationHtml = renderScene(illustrationWithMascotScene, LAYOUTS.youtube_long, 30);
    expect(illustrationHtml).toContain('data-story-mode="asset"');
    expect(illustrationHtml).toContain('data-story-scene-visual="true"');
    expect(illustrationHtml).toContain('static://assets/illustrations/dining-table-rice.png');
    expect(illustrationHtml).toContain('data-story-mascot="true"');
    expect(illustrationHtml).toContain('static://assets/brand/caution.png');

    const emptyVisualScene = makeScene([storyShot], {
      id: 'S04-EMPTY',
      visual_assets: [],
    });
    expect(() => renderScene(emptyVisualScene, LAYOUTS.youtube_long, 30)).toThrow(
      /S04-EMPTY\/SH-S02-STORY.*StoryShot requires/i,
    );
  });

  it.each(['StoryShot', 'TakeawayCard'] as const)('selects the clinic for S01_SH04 in %s', (component) => {
    const rice = 'assets/illustrations/dining-table-rice.png';
    const clinic = 'assets/illustrations/clinic-visit-desk.png';
    const first = makeShotForComponent(component, {id: 'S01_SH01', asset_paths: []});
    const last = makeShotForComponent(component, {
      id: 'S01_SH04', start_frame: first.end_frame, end_frame: first.end_frame + 90,
      asset_paths: [clinic],
      actions: [],
      text_windows: first.text_windows.map((win) => ({
        ...win, start_frame: first.end_frame, end_frame: first.end_frame + 90,
      })),
    });
    const visual_assets = [{path: rice, role: 'whiteboard'}, {path: clinic, role: 'whiteboard'}] as const;
    const scene = makeScene([first, last], {
      id: 'S01', visual_assets: [...visual_assets], duration_frames: last.end_frame,
    });
    const renderAt = (frame: number) => renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <R5ShotScene scene={scene} frame={frame} />
      </LayoutContext.Provider>,
    );
    const early = renderAt(30);
    const late = renderAt(last.start_frame + 30);
    expect(early).toContain(`static://${rice}`);
    expect(early).not.toContain(`static://${clinic}`);
    expect(late).toContain(`static://${clinic}`);
    expect(late).not.toContain(`static://${rice}`);
    const metadataScene = {...scene, visual_assets: [visual_assets[0]]};
    const fromMetadata = renderScene(metadataScene, LAYOUTS.youtube_long, last.start_frame + 30);
    expect(fromMetadata).toContain(`static://${clinic}`);
    expect(fromMetadata).not.toContain(`static://${rice}`);

  });

  it('renders the manifest illustration selected by the Python input for S01_SH04', {timeout: 20000}, async () => {
    const {execFileSync} = await vi.importActual<{execFileSync: (file: string, args: string[],
      options: {cwd: string; env: Record<string, string | undefined>; encoding: 'utf8'}) => string}>('node:child_process');
    const {fileURLToPath} = await vi.importActual<{fileURLToPath: (url: URL) => string}>('node:url');
    const process = await vi.importActual<{env: Record<string, string | undefined>; platform: string}>('node:process');
    const python = process.env.PYH_TEST_PYTHON ?? (process.platform === 'win32'
      ? 'E:/Protect Your Health/.venv/Scripts/python.exe' : 'python3');
    const cwd = fileURLToPath(new URL('../../../', import.meta.url));
    const env = {...process.env, PYTHONPATH: fileURLToPath(new URL('../../../src', import.meta.url))};
    const build = `
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.render.test_input import _clinic_render_input
with TemporaryDirectory() as tmp:
    print(_clinic_render_input(Path(tmp)).model_dump_json())
`;
    const output = execFileSync(python, ['-c', build], {cwd, env, encoding: 'utf8'});
    const payload = RenderInputSchema.parse(JSON.parse(output));
    const [scene] = payload.scenes;
    const clinic = 'assets/illustrations/clinic-visit-desk.png';
    const rice = 'assets/illustrations/dining-table-rice.png';
    const clinicShot = scene.resolved_shots?.find(({id}) => id === 'S01_SH04');
    expect(clinicShot?.asset_paths).toEqual([clinic]);
    expect(payload.r5_assets).toBeUndefined();
    const rendered = renderScene(scene, LAYOUTS.youtube_long, clinicShot!.start_frame + 30);
    expect(rendered).toContain(`static://${clinic}`);
    expect(rendered).not.toContain(`static://${rice}`);
  });

  it('cross-fades overlapping outgoing and incoming shots at shot boundaries without blank white frames', () => {
    const shot1 = makeShotForComponent('TakeawayCard', {
      id: 'S01_SH01',
      start_frame: 0,
      end_frame: 83,
      actions: [],
      text_windows: [
        {
          kind: 'takeaway',
          text: 'Điểm chốt mở đầu',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 83,
        },
      ],
    });
    const shot2 = makeShotForComponent('StoryShot', {
      id: 'S01_SH02',
      start_frame: 83,
      end_frame: 160,
      actions: [],
      asset_paths: ['assets/medanim/sample-organ.svg'],
    });
    const scene = makeScene([shot1, shot2], {id: 'S01', duration_frames: 160});

    for (let f = 83; f < 83 + R5_SHOT_CROSSFADE_FRAMES; f++) {
      const html = renderScene(scene, LAYOUTS.youtube_long, f);
      expect(html).not.toContain('opacity:0.01');
      const outgoingMatch = html.match(/data-r5-transition-layer="outgoing"[^>]*style="[^"]*opacity:([0-9.]+)/);
      const incomingMatch = html.match(/data-r5-transition-layer="incoming"[^>]*style="[^"]*opacity:([0-9.]+)/);
      expect(outgoingMatch).not.toBeNull();
      expect(incomingMatch).not.toBeNull();
      const outgoingOp = Number(outgoingMatch![1]);
      const incomingOp = Number(incomingMatch![1]);
      // Combined overlapping opacity stays at 1.0 and primary visible layer is always >= 0.5 (>= 30%).
      expect(outgoingOp + incomingOp).toBeCloseTo(1, 3);
      expect(Math.max(outgoingOp, incomingOp)).toBeGreaterThanOrEqual(0.5);
    }

    // After crossfade completes, only the incoming shot is rendered.
    const settledHtml = renderScene(scene, LAYOUTS.youtube_long, 83 + R5_SHOT_CROSSFADE_FRAMES);
    expect(settledHtml).not.toContain('data-r5-transition-layer="outgoing"');
    expect(settledHtml).toContain('data-r5-component="StoryShot"');
    expect(settledHtml).not.toContain('opacity:0.01');
  });

  it.each(['ZoomChain', 'ReferenceDistribution', 'VnLabSheet', 'CreditCard'] as const)(
    'keeps %s readable at shot start frame 0 (no 0.01 white-frame dip at scene boundary)',
    (component) => {
      const scene = makeScene([makeShotForComponent(component, {start_frame: 0, end_frame: 180})], {id: 'S02'});
      const html = renderScene(scene, LAYOUTS.youtube_long, 0);
      expect(html).not.toContain('opacity:0.01');
      const opacities = [...html.matchAll(/opacity:([0-9.]+)/g)].map((m) => Number(m[1]));
      expect(opacities.length).toBeGreaterThanOrEqual(1);
      // At least one primary content layer is >= 0.9 immediately at frame 0.
      expect(Math.max(...opacities)).toBeGreaterThanOrEqual(0.9);
    },
  );

  it('S04-like ZoomChain with scale_bar omits raw tier="organ", reveals landmarks sequentially, and never clips at frame 355', () => {
    const shot = makeShotForComponent('ZoomChain', {
      id: 'SH-S04',
      tier: 'organ',
      start_frame: 0,
      end_frame: 360,
      actions: [
        {
          actor: 'filtrate',
          compartment: 'kidney',
          change: 'filter',
          outcome: 'urine_formed',
          start_frame: 0,
          end_frame: 360,
        },
      ],
      text_windows: [
        {
          kind: 'scale_bar',
          text: 'Hai quả thận → Hệ tiết niệu → Lọc 200 L/ngày',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 360,
        },
        {
          kind: 'label',
          text: 'Hai quả thận',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 120,
        },
        {
          kind: 'label',
          text: 'Hệ tiết niệu',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 120,
          end_frame: 260,
        },
        {
          kind: 'label',
          text: 'Lọc 200 L/ngày',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 260,
          end_frame: 360,
        },
      ],
    });
    const scene = makeScene([shot], {id: 'S04', duration_frames: 360});
    const extractLandmarksSection = (html: string): string => {
      const start = html.indexOf('data-zoom-landmarks="true"');
      const end = html.indexOf('data-r5-component="ScaleChain"');
      expect(start).toBeGreaterThan(-1);
      expect(end).toBeGreaterThan(start);
      return html.slice(start, end);
    };

    const html10 = renderScene(scene, LAYOUTS.youtube_long, 10);
    expect(html10).not.toContain('data-tier-id="organ"');
    expect(html10).not.toContain('>organ<');
    const lm10 = extractLandmarksSection(html10);
    expect(lm10).toContain('Hai quả thận');
    expect(lm10).not.toContain('Hệ tiết niệu');
    expect(lm10).not.toContain('Lọc 200 L/ngày');

    const html120 = renderScene(scene, LAYOUTS.youtube_long, 120);
    expect(html120).not.toContain('>organ<');
    expect(extractLandmarksSection(html120)).toContain('Hệ tiết niệu');

    const html260 = renderScene(scene, LAYOUTS.youtube_long, 260);
    expect(html260).not.toContain('>organ<');
    expect(extractLandmarksSection(html260)).toContain('Lọc 200 L/ngày');

    for (const layout of [LAYOUTS.youtube_long, LAYOUTS.vertical_clip]) {
      const html355 = renderScene(scene, layout, 355);
      const lm355 = extractLandmarksSection(html355);
      expect(lm355).toContain('Lọc 200 L/ngày');
      const boxMatches = [
        ...lm355.matchAll(
          /data-landmark-id="[^"]+"[^>]*style="[^"]*left:([0-9.-]+)px;top:([0-9.-]+)px;width:([0-9.-]+)px;height:([0-9.-]+)px/g,
        ),
      ];
      expect(boxMatches.length).toBeGreaterThanOrEqual(1);
      for (const m of boxMatches) {
        const left = Number(m[1]);
        const top = Number(m[2]);
        const width = Number(m[3]);
        const height = Number(m[4]);
        expect(left).toBeGreaterThanOrEqual(0);
        expect(top).toBeGreaterThanOrEqual(0);
        expect(left + width).toBeLessThanOrEqual(layout.frame.width);
        expect(top + height).toBeLessThanOrEqual(layout.frame.height);
      }
    }
  });

  it('localizes ScaleChain tier="physiology" and tier="cellular" when no scale_bar is provided', () => {
    const physiologyShot = makeShotForComponent('ScaleChain', {
      id: 'SH-PHYS',
      tier: 'physiology',
      asset_paths: [],
      text_windows: [],
    });
    const physiologyHtml = renderScene(makeScene([physiologyShot], {id: 'S10'}), LAYOUTS.youtube_long, 20);
    expect(physiologyHtml).toContain('>Sinh lý<');
    expect(physiologyHtml).not.toContain('>physiology<');

    const cellularShot = makeShotForComponent('ScaleChain', {
      id: 'SH-CELL',
      tier: 'cellular',
      asset_paths: [],
      text_windows: [],
    });
    const cellularHtml = renderScene(makeScene([cellularShot], {id: 'S11'}), LAYOUTS.youtube_long, 20);
    expect(cellularHtml).toContain('>Tế bào<');
    expect(cellularHtml).not.toContain('>cellular<');
  });

  it('reveals labels progressively on single-action ScaleChain without anatomy.cues and preserves anatomy.cues progression', () => {
    const shot = makeShotForComponent('ScaleChain', {
      id: 'SH-S15',
      tier: 'organ',
      asset_paths: [],
      start_frame: 0,
      end_frame: 300,
      actions: [
        {
          actor: 'oxalate',
          compartment: 'tubule',
          change: 'flow',
          outcome: 'filtered',
          start_frame: 0,
          end_frame: 300,
        },
      ],
      text_windows: [
        {
          kind: 'scale_bar',
          text: 'Thận → Ống thận → Tinh thể',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 300,
        },
        {
          kind: 'label',
          text: 'Lòng ống thận',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 300,
        },
        {
          kind: 'label',
          text: 'Tế bào ống thận',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 300,
        },
        {
          kind: 'label',
          text: 'Oxalat hòa tan',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 300,
        },
      ],
    });

    const anatomyNoCues = {
      subject: 'renal_tubule_oxalate' as const,
      state: 'diseased' as const,
      severity: 0.7,
      motion: 'progressive',
    };
    const noCueEarly = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomyNoCues, 0);
    const noCueLate = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomyNoCues, 290);
    expect(noCueEarly.visibleLabels.length).toBeLessThan(3);
    expect(noCueLate.visibleLabels.length).toBe(3);
    expect(noCueEarly.activeLabelWindows.map((w) => w.text)).toEqual(['Lòng ống thận']);
    expect(noCueLate.activeLabelWindows.map((w) => w.text)).toContain('Oxalat hòa tan');

    const noCueScene = makeScene([shot], {
      id: 'S15',
      duration_frames: 300,
      visual: 'anatomy_animation',
      anatomy: anatomyNoCues,
    });
    const noCueHtml0 = renderScene(noCueScene, LAYOUTS.youtube_long, 0);
    const noCueHtml290 = renderScene(noCueScene, LAYOUTS.youtube_long, 290);
    expect(noCueHtml0).toContain('Lòng ống thận');
    expect(noCueHtml0).not.toContain('Oxalat hòa tan');
    expect(noCueHtml290).toContain('Oxalat hòa tan');

    const anatomyWithCues = {
      ...anatomyNoCues,
      cues: [
        {word: 'Lòng', action: 'flow', start_frame: 0},
        {word: 'Tế', action: 'reclaim', start_frame: 100},
        {word: 'Oxalat', action: 'crystallize', start_frame: 200},
      ],
    };
    const cueState0 = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomyWithCues, 10);
    const cueState1 = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomyWithCues, 110);
    const cueState2 = computeScaleChainAnatomyState(shot, LAYOUTS.youtube_long, anatomyWithCues, 220);
    expect(cueState0.visibleLabels.length).toBe(1);
    expect(cueState1.visibleLabels.length).toBe(2);
    expect(cueState2.visibleLabels.length).toBe(3);
    expect(cueState0.cueProgress?.crystallize).toBe(0);
    expect(cueState2.cueProgress?.crystallize).toBeGreaterThan(0);
  });

  it.each([
    ['youtube_long', LAYOUTS.youtube_long],
    ['vertical_clip', LAYOUTS.vertical_clip],
  ] as const)(
    'brand_outro with CreditCard shot shows credit first and PYH logo + channel name for final >= 2s in %s',
    (format, layout) => {
      const duration = 246;
      const creditShot = makeShotForComponent('CreditCard', {
        id: 'S51_SH01',
        start_frame: 0,
        end_frame: duration,
      });
      const outroScene = makeScene([creditShot], {
        id: 'S51',
        duration_frames: duration,
        visual: 'brand_outro',
        visual_assets: [
          {path: 'assets/brand/pyh-logo.svg', role: 'brand'},
          {path: 'assets/brand/thumbs_up.png', role: 'mascot', pose: 'thumbs_up'},
        ],
      });

      const window = computeR5BrandOutroWindow(duration);
      expect(window.holdFrames).toBeGreaterThanOrEqual(R5_BRAND_OUTRO_MIN_HOLD_FRAMES);
      expect(window.brandStartFrame).toBeGreaterThan(0);

      // Early in the scene, CC BY credits are shown before the brand outro card takes over.
      const creditHtml = renderScene(outroScene, layout, 30);
      expect(creditHtml).toContain('data-r5-component="CreditCard"');
      expect(creditHtml).toContain('Nguồn hình ảnh khoa học');
      expect(creditHtml).not.toContain('data-r5-brand-outro="true"');

      // In the final >= 2 seconds and at the very last frame, logo + channel name are visible.
      for (const frame of [duration - R5_BRAND_OUTRO_MIN_HOLD_FRAMES, duration - 1]) {
        const tailHtml = renderScene(outroScene, layout, frame);
        expect(tailHtml).toContain('data-r5-brand-outro="true"');
        expect(tailHtml).toContain('data-r5-outro-logo="true"');
        expect(tailHtml).toContain('static://assets/brand/pyh-logo.svg');
        expect(tailHtml).toContain('data-r5-outro-channel-name="true"');
        expect(tailHtml).toContain(R5_BRAND_OUTRO_CHANNEL_NAME);
        expect(tailHtml).toContain('data-r5-outro-disclaimer="true"');
        expect(tailHtml).toContain(R5_BRAND_OUTRO_DISCLAIMER);
        expect(tailHtml).toContain('Like &amp; Subscribe');
        expect(tailHtml).toContain('Cảm ơn bạn đã xem video!');
        expect(tailHtml).toContain('data-r5-outro-mascot="true"');
      }

      const finalHtml = renderScene(outroScene, layout, duration - 1);
      expect(finalHtml).toContain('opacity:1');
      if (format === 'youtube_long') {
        expect(finalHtml).not.toContain('aria-label="Phụ đề đang đọc"');
      } else {
        expect(finalHtml).toContain('data-shorts-captions="true"');
      }
    },
  );

  it('shows each non-anatomy illustration at most once across scenes and replaces 2nd+ appearances with KeyPointCard while keeping anatomy assets', () => {
    const sharedIllus = 'assets/illustrations/calendar-study-timeline.png';
    const anatomyAsset = 'assets/r5/servier-liver-gallbladder.png';
    const r5Assets = [
      {id: 'liver', path: anatomyAsset, author: 'Servier', license: 'CC BY 4.0'},
    ];

    const scene1 = makeScene(
      [
        makeShotForComponent('StoryShot', {
          id: 'S05_SH02',
          asset_paths: [sharedIllus],
          text_windows: [{kind: 'label', text: 'Tổng quan', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 90}],
        }),
      ],
      {
        id: 'S05',
        on_screen_text: 'Cần bằng chứng trên người bệnh',
        visual_assets: [{path: sharedIllus, role: 'whiteboard'}],
      },
    );
    const scene2 = makeScene(
      [
        makeShotForComponent('StoryShot', {
          id: 'S21_SH03',
          asset_paths: [sharedIllus],
          text_windows: [{kind: 'label', text: 'Tháng 09/2025', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 90}],
        }),
      ],
      {
        id: 'S21',
        on_screen_text: 'Cập nhật tổng quan mới nhất tháng 09/2025',
        visual_assets: [{path: sharedIllus, role: 'whiteboard'}],
      },
    );
    const scene3 = makeScene(
      [
        makeShotForComponent('ZoomChain', {
          id: 'S36_SH01',
          tier: 'organ',
          asset_paths: [anatomyAsset],
          text_windows: [{kind: 'label', text: 'Gan', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 90}],
        }),
      ],
      {id: 'S36', visual_assets: []},
    );

    const repeatedMap = computeRepeatedIllustrationMap([scene1, scene2, scene3]);
    expect(repeatedMap.has('S05')).toBe(false);
    expect(repeatedMap.get('S21')?.has(sharedIllus)).toBe(true);
    expect(repeatedMap.has('S36')).toBe(false);

    // 1st appearance renders the illustration image normally.
    const html1 = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <R5ShotScene
          scene={scene1}
          assets={r5Assets}
          suppressedIllustrationPaths={repeatedMap.get('S05')}
          frame={15}
        />
      </LayoutContext.Provider>,
    );
    expect(html1).toContain('data-r5-component="StoryShot"');
    expect(html1).toContain(`static://${sharedIllus}`);

    // 2nd appearance suppresses the repeated image and renders KeyPointCard with approved scene text.
    const html2 = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <R5ShotScene
          scene={scene2}
          assets={r5Assets}
          suppressedIllustrationPaths={repeatedMap.get('S21')}
          frame={15}
        />
      </LayoutContext.Provider>,
    );
    expect(html2).toContain('data-r5-component="KeyPointCard"');
    expect(html2).toContain('Cập nhật tổng quan mới nhất tháng 09/2025');
    expect(html2).not.toContain('>Tháng 09/2025<');
    expect(html2).not.toContain(`static://${sharedIllus}`);
  });

  it('auto-selects the 4 new mechanism SVGs for S11/S12/S14/S17-S18 and KeyPointCard for S15/S16', () => {
    const baseAnatomy = {state: 'diseased' as const, severity: 0.5, motion: 'x'};
    const s11 = makeScene(
      [makeShotForComponent('ScaleChain', {id: 'S11_SH01', tier: 'energy_protein', asset_paths: [], text_windows: [{kind: 'scale_bar', text: 'Năng lượng → Đạm', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180}]})],
      {id: 'S11', narration: 'Bữa ăn cần đủ cả năng lượng lẫn đạm.', anatomy: {...baseAnatomy, subject: 'muscle_protein_turnover'}},
    );
    expect(selectScaleChainPresentation(s11, s11.resolved_shots![0])).toEqual({mode: 'anatomy', diagramId: 'energy_protein_meal_balance'});
    expect(renderScene(s11, LAYOUTS.youtube_long, 30)).toContain('data-anatomy-diagram="energy_protein_meal_balance"');

    const s12 = makeScene(
      [makeShotForComponent('ScaleChain', {id: 'S12_SH01', tier: 'deficit_risk', asset_paths: [], text_windows: [{kind: 'scale_bar', text: 'Khẩu phần kiêng → Suy dinh dưỡng', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180}]})],
      {id: 'S12', narration: 'Khẩu phần kiêng thiếu năng lượng, đạm và vi chất.', anatomy: {...baseAnatomy, subject: 'muscle_wasting_section'}},
    );
    expect(selectScaleChainPresentation(s12, s12.resolved_shots![0])).toEqual({mode: 'anatomy', diagramId: 'restrictive_diet_gap'});
    expect(renderScene(s12, LAYOUTS.youtube_long, 30)).toContain('data-anatomy-diagram="restrictive_diet_gap"');

    const s14 = makeScene(
      [makeShotForComponent('ScaleChain', {id: 'S14_SH01', tier: 'pathophysiology', asset_paths: [], text_windows: [{kind: 'scale_bar', text: 'Ít vật liệu → Tăng tháo dỡ', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180}]})],
      {id: 'S14', narration: 'Ví cơ thể như xưởng sửa chữa: vừa ít vật liệu đưa vào, vừa tăng tháo dỡ bên trong. Đừng hiểu thành khối u đang ngoạm cơ.', anatomy: {...baseAnatomy, subject: 'muscle_tumor_amino_acid_balance'}},
    );
    const s14Html = renderScene(s14, LAYOUTS.youtube_long, 30);
    expect(s14Html).toContain('data-anatomy-diagram="cachexia_workshop_balance"');
    expect(s14Html).not.toContain('data-layer="tumor-uptake"');
    expect(s14Html).not.toContain('Khối u');

    const s18 = makeScene(
      [makeShotForComponent('ScaleChain', {id: 'S18_SH01', tier: 'pathology', asset_paths: [], text_windows: []})],
      {id: 'S18', narration: 'Cái cân ở nhà cộng gộp hết, không soi riêng cơ đang rút hay mỡ đang che.', anatomy: {...baseAnatomy, subject: 'muscle_wasting_section'}},
    );
    expect(renderScene(s18, LAYOUTS.youtube_long, 30)).toContain('data-anatomy-diagram="scale_vs_muscle_composition"');

    const s15 = makeScene(
      [makeShotForComponent('ScaleChain', {id: 'S15_SH01', tier: 'pathophysiology', asset_paths: [], text_windows: [{kind: 'label', text: 'Đánh giá thêm', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180}]})],
      {id: 'S15', on_screen_text: 'Tăng ăn đơn thuần có thể chưa chặn mất cân', narration: 'Tăng ăn chưa chặn được mất cân, cần đánh giá thêm.', anatomy: {...baseAnatomy, subject: 'muscle_tumor_amino_acid_balance'}},
    );
    expect(selectScaleChainPresentation(s15, s15.resolved_shots![0])).toEqual({mode: 'key_point_card'});
    const s15Html = renderScene(s15, LAYOUTS.youtube_long, 30);
    expect(s15Html).toContain('data-r5-component="KeyPointCard"');
    expect(s15Html).toContain('Tăng ăn đơn thuần có thể chưa chặn mất cân');
  });

  it('fixes ZoomChain orientation badges, organ anchors, and S36 paired Gan + Thận layout', () => {
    const muscleShot = makeShotForComponent('ZoomChain', {
      id: 'S43_SH03',
      tier: 'tissue',
      asset_paths: ['assets/r5/assets/reactome-muscle-R-ICO-014108.svg'],
      text_windows: [{kind: 'label', text: 'Suy dinh dưỡng', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 180}],
    });
    const muscleHtml = renderScene(makeScene([muscleShot], {id: 'S43'}), LAYOUTS.youtube_long, 30);
    expect(muscleHtml).toContain('data-body-orientation="none"');
    expect(muscleHtml).not.toContain('PHẢI (cơ thể)');
    expect(muscleHtml).not.toContain('TRÁI (cơ thể)');

    const s36Shots = [
      makeShotForComponent('ZoomChain', {
        id: 'S36_SH01',
        tier: 'organ',
        start_frame: 0,
        end_frame: 90,
        actions: [],
        asset_paths: ['assets/r5/servier-liver-gallbladder.png'],
        text_windows: [{kind: 'label', text: 'Cân nặng', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 90}],
      }),
      makeShotForComponent('ZoomChain', {
        id: 'S36_SH02',
        tier: 'organ',
        start_frame: 90,
        end_frame: 180,
        actions: [],
        asset_paths: ['assets/r5/servier-kidney-section.png'],
        text_windows: [{kind: 'label', text: 'Gan thận', claim_ids: [], exception_reason: null, start_frame: 90, end_frame: 180}],
      }),
    ];
    const s36Scene = makeScene(s36Shots, {
      id: 'S36',
      on_screen_text: 'Cần xem cân nặng, chức năng cơ quan và khả năng ăn',
      narration: 'Mức đạm phù hợp phải tính theo cân nặng và sức làm việc của gan thận ở từng người.',
    });
    const s36Sh1Html = renderScene(s36Scene, LAYOUTS.youtube_long, 30);
    expect(s36Sh1Html).toContain('data-zoom-paired="true"');
    expect(s36Sh1Html).toContain('data-paired-label="liver"');
    expect(s36Sh1Html).toContain('data-paired-label="kidney"');
    expect(s36Sh1Html).toContain('>Gan<');
    expect(s36Sh1Html).toContain('>Thận<');
    expect(s36Sh1Html).not.toContain('>Cân nặng<');
    expect(s36Sh1Html).not.toContain('>Gan thận<');
    expect(s36Sh1Html).not.toContain('PHẢI (cơ thể)');
  });

  it('suppresses intra-scene repeated illustrations (keeping S02_SH04 meal clean) and progresses multi-shot KeyPointCards via scene.words', () => {
    const meal = 'assets/illustrations/balanced-meal-desk.png';
    const s02Shots = [
      makeShotForComponent('TakeawayCard', {
        id: 'S02_SH01',
        kind: 'story',
        tier: null,
        start_frame: 0,
        end_frame: 60,
        actions: [],
        asset_paths: [meal],
        text_windows: [{kind: 'question', text: 'Vì sao người bệnh có thể mất cơ?', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 60}],
      }),
      makeShotForComponent('TakeawayCard', {
        id: 'S02_SH02',
        kind: 'story',
        tier: null,
        start_frame: 60,
        end_frame: 120,
        actions: [],
        asset_paths: [meal],
        text_windows: [{kind: 'question', text: 'Bữa tới hỏi gì để ăn đủ?', claim_ids: [], exception_reason: null, start_frame: 60, end_frame: 120}],
      }),
      makeShotForComponent('StoryShot', {
        id: 'S02_SH04',
        kind: 'story',
        tier: null,
        start_frame: 120,
        end_frame: 180,
        actions: [],
        asset_paths: [meal],
        text_windows: [{kind: 'label', text: 'Bữa ăn', claim_ids: [], exception_reason: null, start_frame: 120, end_frame: 180}],
      }),
    ];
    const s02Scene = makeScene(s02Shots, {
      id: 'S02',
      on_screen_text: 'Ba câu hỏi: đường nội sinh, khối cơ, bữa ăn',
      narration: 'Rồi vì sao người bệnh có thể mất cơ, và ăn thêm có giải quyết hết được không? Ngay bữa tới, bạn nên hỏi gì để biết mình đang ăn đủ?',
      visual_assets: [{path: meal, role: 'whiteboard'}],
    });
    const intra = computeIntraSceneSuppressedMap(s02Scene, s02Shots);
    expect(intra.get('S02_SH01')).toBe(meal);
    expect(intra.get('S02_SH02')).toBe(meal);
    expect(intra.has('S02_SH04')).toBe(false);
    expect(renderScene(s02Scene, LAYOUTS.youtube_long, 20)).toContain('data-r5-component="KeyPointCard"');
    expect(renderScene(s02Scene, LAYOUTS.youtube_long, 80)).toContain('data-r5-component="KeyPointCard"');
    const sh4Html = renderScene(s02Scene, LAYOUTS.youtube_long, 150);
    expect(sh4Html).toContain('data-r5-component="StoryShot"');
    expect(sh4Html).toContain(`static://${meal}`);

    // Multi-shot KeyPointCard progression via scene.words (no identical frozen repeat across shots).
    const folder = 'assets/illustrations/clinical-study-folders.png';
    const s45Shots = [
      makeShotForComponent('StoryShot', {
        id: 'S45_SH01',
        kind: 'story',
        tier: null,
        start_frame: 0,
        end_frame: 90,
        actions: [],
        asset_paths: [folder],
        text_windows: [{kind: 'label', text: 'Tuần cuối đời', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 90}],
      }),
      makeShotForComponent('StoryShot', {
        id: 'S45_SH02',
        kind: 'story',
        tier: null,
        start_frame: 90,
        end_frame: 180,
        actions: [],
        asset_paths: [folder],
        text_windows: [{kind: 'label', text: 'Đội chăm sóc', claim_ids: [], exception_reason: null, start_frame: 90, end_frame: 180}],
      }),
    ];
    const s45Scene = makeScene(s45Shots, {
      id: 'S45',
      on_screen_text: 'Những tuần cuối đời: ưu tiên sự thoải mái và mong muốn',
      narration: 'Ở những tuần cuối đời, mục tiêu chuyển sang giữ sự dễ chịu và tôn trọng mong muốn của người bệnh. Việc điều chỉnh hay ngừng hỗ trợ dinh dưỡng vẫn phải bàn trực tiếp với đội chăm sóc.',
      words: [
        {text: 'Ở', start_frame: 0, end_frame: 10},
        {text: 'những', start_frame: 10, end_frame: 20},
        {text: 'tuần', start_frame: 20, end_frame: 30},
        {text: 'cuối', start_frame: 30, end_frame: 40},
        {text: 'đời', start_frame: 40, end_frame: 50},
        {text: 'Việc', start_frame: 95, end_frame: 105},
        {text: 'điều', start_frame: 105, end_frame: 115},
        {text: 'chỉnh', start_frame: 115, end_frame: 130},
        {text: 'trực', start_frame: 140, end_frame: 155},
        {text: 'tiếp', start_frame: 155, end_frame: 170},
      ],
      visual_assets: [{path: folder, role: 'whiteboard'}],
    });
    const suppressedSet = new Set([folder]);
    const renderWithSuppressed = (f: number) =>
      renderToStaticMarkup(
        <LayoutContext.Provider value={LAYOUTS.youtube_long}>
          <R5ShotScene scene={s45Scene} suppressedIllustrationPaths={suppressedSet} frame={f} />
        </LayoutContext.Provider>,
      );
    const s45Sh1 = renderWithSuppressed(30);
    const s45Sh2 = renderWithSuppressed(130);
    expect(s45Sh1).toContain('Những tuần cuối đời: ưu tiên sự thoải mái và mong muốn');
    expect(s45Sh2).toContain('Việc điều chỉnh hay ngừng hỗ trợ dinh dưỡng vẫn phải bàn trực tiếp với đội chăm sóc.');
    expect(s45Sh2).not.toContain('Những tuần cuối đời: ưu tiên sự thoải mái và mong muốn');
  });

  it('centers S43_SH03 landmark anchor dot inside the ZoomChain highlight ring and never leaks internal Latin tier keys', () => {
    const musclePath = 'assets/r5/assets/reactome-muscle-R-ICO-014108.svg';
    const s43Shot = makeShotForComponent('ZoomChain', {
      id: 'S43_SH03',
      kind: 'mechanism',
      tier: 'tissue',
      start_frame: 0,
      end_frame: 60,
      actions: [],
      asset_paths: [musclePath],
      text_windows: [
        {kind: 'label', text: 'Suy dinh dưỡng', claim_ids: ['C08'], exception_reason: null, start_frame: 0, end_frame: 60},
      ],
    });
    const s43Scene = makeScene([s43Shot], {
      id: 'S43',
      visual_assets: [{path: musclePath, role: 'whiteboard'}],
    });
    const html43 = renderScene(s43Scene, LAYOUTS.youtube_long, 30);
    const toCx = Number(html43.match(/data-anchor-point="to"[^>]*cx="(\d+(?:\.\d+)?)"/)?.[1] ?? NaN);
    const toCy = Number(html43.match(/data-anchor-point="to"[^>]*cy="(\d+(?:\.\d+)?)"/)?.[1] ?? NaN);
    const lmCx = Number(html43.match(/data-landmark-anchor="S43_SH03-lm-0"[^>]*cx="(\d+(?:\.\d+)?)"/)?.[1] ?? NaN);
    const lmCy = Number(html43.match(/data-landmark-anchor="S43_SH03-lm-0"[^>]*cy="(\d+(?:\.\d+)?)"/)?.[1] ?? NaN);
    const stageLeft = Number(html43.match(/data-zoom-stage="true"[^>]*style="[^"]*left:(\d+(?:\.\d+)?)px/)?.[1] ?? 0);
    const stageTop = Number(html43.match(/data-zoom-stage="true"[^>]*style="[^"]*top:(\d+(?:\.\d+)?)px/)?.[1] ?? 0);
    expect(Math.abs(stageLeft + toCx - lmCx)).toBeLessThanOrEqual(1.5);
    expect(Math.abs(stageTop + toCy - lmCy)).toBeLessThanOrEqual(1.5);

    // Ensure internal keys like pathology / deficit_risk / energy_protein / organ / cell / filenames never appear visibly.
    const internalKeysShot = makeShotForComponent('ScaleChain', {
      id: 'S18_SH01',
      tier: 'pathology',
      text_windows: [{kind: 'label', text: 'Cái cân', claim_ids: ['C04'], exception_reason: null, start_frame: 0, end_frame: 60}],
    });
    const internalScene = makeScene([internalKeysShot], {
      id: 'S18',
      anatomy: {subject: 'muscle_wasting_section', state: 'diseased', severity: 0.7, motion: 'y'},
    });
    const internalHtml = renderScene(internalScene, LAYOUTS.youtube_long, 30);
    expect(internalHtml).not.toContain('data-r5-component="ScaleChain"');
    expect(internalHtml).toContain('data-anatomy-diagram="scale_vs_muscle_composition"');
    const visibleText = internalHtml.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
    for (const forbidden of ['pathology', 'deficit_risk', 'energy_protein', 'pathophysiology', 'organ', 'cell', 'servier-', 'reactome-', '.png', '.svg']) {
      expect(visibleText).not.toContain(forbidden);
    }
  });

  it('scans every production shot in v/p render-input for leaked internal keys, slugs, filenames, or unapproved Latin tokens', () => {
    const renderInputPath =
      'C:/Users/anhtu/.gemini/antigravity-cli/brain/efa7b752-9dae-41b5-8770-1ece45377a07/scratch/v/p/revisions/004/renders/render-input.json';
    if (!existsSync(renderInputPath)) {
      return;
    }
    const raw = JSON.parse(readFileSync(renderInputPath, 'utf-8'));
    const parsed = parseRenderInput(raw);
    const repeatedIllustrations = computeRepeatedIllustrationMap(parsed.scenes);
    const creditAssets = collectVideoCreditAssets({
      r5_assets: parsed.r5_assets,
      scenes: parsed.scenes,
      audio_file: parsed.audio_file,
    });

    const APPROVED_LATIN_TOKENS = new Set([
      'PYH', 'PROTECT', 'YOUR', 'HEALTH', 'ESPEN', 'ASCO', 'CSCO', 'WHO', 'GLOBOCAN',
      'IARC', 'PET', 'CT', 'FDG', 'BMI', 'SGA', 'PG', 'GLIM', 'RCT', 'DNA', 'ATP',
      'KCAL', 'KG', 'MG', 'G', 'DL', 'ML', 'L', 'MMOL', 'UMOL', 'CM', 'MM',
      'COVID', 'PD', 'IGF', 'IL', 'TNF', 'NF', 'KB', 'MTOR', 'AKT', 'AMPK',
      'SERVIER', 'MEDICAL', 'ART', 'REACTOME', 'WIKIMEDIA', 'COMMONS', 'CC', 'BY', 'SA',
      'FLUX', 'KLEIN', 'B', 'BLACK', 'FOREST', 'LABS', 'APACHE', 'ACE', 'STEP', 'MIT',
      'AXIT', 'AMIN', 'PROTEIN', 'RR', 'KTC',
      'H', 'F', 'R', 'ICO', 'PMID', 'DOI', 'URL', 'HTTPS', 'HTTP',
    ]);

    const FORBIDDEN_INTERNAL_KEYS = [
      'pathology', 'deficit_risk', 'energy_protein', 'pathophysiology',
      'organ', 'cell', 'tissue', 'system', 'molecule', 'mechanism',
      'story', 'takeaway', 'scalechain', 'zoomchain',
    ];

    let totalShotsScanned = 0;
    const leaks: string[] = [];

    for (const scene of parsed.scenes) {
      if (!scene.resolved_shots?.length) continue;
      for (const shot of scene.resolved_shots) {
        totalShotsScanned += 1;
        const midFrame = Math.floor((shot.start_frame + shot.end_frame) / 2);
        const html = renderToStaticMarkup(
          <LayoutContext.Provider value={LAYOUTS.youtube_long}>
            <R5ShotScene
              scene={scene}
              r5Contract={parsed.r5_contract}
              assets={parsed.r5_assets}
              creditAssets={creditAssets}
              frame={midFrame}
              suppressedIllustrationPaths={repeatedIllustrations.get(scene.id)}
            />
          </LayoutContext.Provider>,
        );
        const visibleText = html
          .replace(/<style[\s\S]*?<\/style>/gi, ' ')
          .replace(/<[^>]+>/g, ' ')
          .replace(/&gt;|&lt;|&amp;|&quot;|&#39;/g, ' ')
          .replace(/\s+/g, ' ')
          .trim();

        for (const key of FORBIDDEN_INTERNAL_KEYS) {
          if (new RegExp(`\\b${key}\\b`, 'i').test(visibleText)) {
            leaks.push(`${scene.id}/${shot.id}: leaked internal key "${key}" in "${visibleText.slice(0, 120)}"`);
          }
        }
        if (/\b[a-z]+_[a-z0-9_]+\b/i.test(visibleText) || /\.(png|svg|jpg|jpeg|webp|mp4|wav)\b/i.test(visibleText)) {
          leaks.push(`${scene.id}/${shot.id}: leaked slug/filename in "${visibleText}"`);
        }

        // Check unapproved ASCII-only multi-char Latin words outside CreditCard/S51 legal/credit attribution
        const isCreditShot = shot.component === 'CreditCard' || scene.id === 'S51';
        if (!isCreditShot) {
          const fullWords: string[] = visibleText.match(/\p{L}+/gu) ?? [];
          const asciiWords = fullWords.filter((w) => /^[A-Za-z]{2,}$/.test(w));
          for (const w of asciiWords) {
            const upper = w.toUpperCase();
            if (APPROVED_LATIN_TOKENS.has(upper)) continue;
            // Allow common unaccented Vietnamese words (e.g., gan, cơ, suy, dinh, an, u, ta, la, ra, va, ma, cho, hay, khong, nguoi, ...)
            const VN_NO_DIACRITIC = new Set([
              'AN', 'AI', 'BA', 'BAN', 'BAO', 'BEN', 'BO', 'CA', 'CAI', 'CAN', 'CAM', 'CAO', 'CAY',
              'CHA', 'CHAM', 'CHAN', 'CHAT', 'CHE', 'CHI', 'CHIA', 'CHO', 'CHU', 'CHUA', 'CHUNG',
              'CO', 'CON', 'CUA', 'CUNG', 'CUOC', 'DA', 'DAI', 'DAM', 'DAN', 'DANG', 'DAO', 'DAT',
              'DAU', 'DAY', 'DE', 'DEM', 'DEN', 'DI', 'DIEU', 'DINH', 'DO', 'DOI', 'DONG', 'DU', 'DUA',
              'DUC', 'DUNG', 'DUOC', 'DUONG', 'EM', 'GA', 'GAM', 'GAN', 'GAP', 'GAY', 'GHI', 'GIA', 'GIAM',
              'GIAI', 'GIAN', 'GIANG', 'GIAO', 'GIAY', 'GIO', 'GIU', 'GIUP', 'GOI', 'GOM', 'GOP', 'HA', 'HAI',
              'HAM', 'HAN', 'HANG', 'HAO', 'HAY', 'HE', 'HEO', 'HET', 'HIEU', 'HINH', 'HO', 'HOA', 'HOAC', 'HOAT',
              'HOC', 'HOI', 'HON', 'HOP', 'HUONG', 'ICH', 'IN', 'IT', 'KE', 'KEO', 'KET', 'KHA', 'KHAC',
              'KHAM', 'KHANG', 'KHI', 'KHOA', 'KHOAN', 'KHOANG', 'KHOE', 'KHOI', 'KHONG', 'KHU', 'KI', 'KIA', 'KIEM', 'KIEN',
              'KIM', 'KINH', 'LA', 'LAI', 'LAM', 'LAN', 'LAO', 'LAY', 'LEN', 'LO', 'LOAI', 'LOI',
              'LON', 'LUONG', 'MA', 'MAC', 'MAI', 'MAN', 'MANG', 'MAT', 'MAU', 'MAY', 'ME', 'MEN',
              'MET', 'MINH', 'MO', 'MOI', 'MON', 'MONG', 'MOT', 'MUA', 'MUC', 'MUOI', 'MUON', 'NA', 'NAM',
              'NANG', 'NAO', 'NAY', 'NEN', 'NEU', 'NGAI', 'NGAN', 'NGAY', 'NGHE', 'NGHI', 'NGOAI',
              'NGON', 'NGU', 'NGUOI', 'NGUON', 'NGUY', 'NHA', 'NHAN', 'NHANH', 'NHAU', 'NHE', 'NHIEU', 'NHIN',
              'NHOM', 'NHU', 'NHUNG', 'NO', 'NOI', 'NON', 'NONG', 'NUOC', 'NUOI', 'ONG', 'PHA',
              'PHAI', 'PHAN', 'PHAP', 'PHAT', 'PHI', 'PHONG', 'PHU', 'PHUC', 'PHUT', 'QUA', 'QUAN',
              'QUANH', 'QUAY', 'QUEN', 'QUY', 'RA', 'RANG', 'RAT', 'RIENG', 'RO', 'ROI', 'RONG',
              'RUOT', 'SA', 'SAI', 'SAN', 'SANG', 'SAO', 'SAU', 'SE', 'SINH', 'SO', 'SOI', 'SONG', 'SU',
              'SUC', 'SUNG', 'SUOT', 'SUY', 'TA', 'TAC', 'TAI', 'TAM', 'TAN', 'TANG', 'TAO', 'TAP',
              'TAY', 'TE', 'THAI', 'THAM', 'THAN', 'THANG', 'THANH', 'THAO', 'THAP', 'THAT', 'THAY',
              'THE', 'THEM', 'THEO', 'THI', 'THIEU', 'THIT', 'THO', 'THOI', 'THONG', 'THU', 'THUA',
              'THUC', 'THUOC', 'THUONG', 'TI', 'TICH', 'TIEN', 'TIEP', 'TIEU', 'TIM', 'TIN', 'TINH',
              'TO', 'TOAN', 'TOC', 'TOI', 'TOM', 'TON', 'TONG', 'TOT', 'TRA', 'TRAI', 'TRANG', 'TRANH',
              'TRE', 'TREN', 'TRI', 'TRIEU', 'TRONG', 'TRUOC', 'TRUYEN', 'TU', 'TUAN', 'TUI', 'TUOI',
              'TUONG', 'TUY', 'UNG', 'UONG', 'UU', 'VA', 'VAI', 'VAN', 'VAO', 'VAT', 'VE', 'VI',
              'VIEC', 'VIEM', 'VIEN', 'VO', 'VOI', 'VON', 'VUA', 'VUNG', 'XA', 'XAU', 'XEM', 'XET',
              'XIN', 'XO', 'XONG', 'XU', 'XUONG',
            ]);
            if (!VN_NO_DIACRITIC.has(upper)) {
              leaks.push(`${scene.id}/${shot.id}: unexpected ASCII Latin token "${w}" in "${visibleText}"`);
            }
          }
        }
      }
    }

    expect(totalShotsScanned).toBe(117);
    expect(leaks).toEqual([]);
  });

  it('falls back medical-literature-stack.png (S20_SH01) to distinct PYH-003 KeyPointCard text without losing S20_SH02 progression', () => {
    const mls = 'assets/illustrations/medical-literature-stack.png';
    const s20Sh01 = makeShotForComponent('StoryShot', {
      id: 'S20_SH01',
      kind: 'story',
      tier: null,
      start_frame: 0,
      end_frame: 140,
      actions: [],
      asset_paths: [mls],
      text_windows: [{kind: 'label', text: 'Nghiên cứu', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 65}],
    });
    const s20Sh02 = makeShotForComponent('TakeawayCard', {
      id: 'S20_SH02',
      kind: 'recap',
      tier: null,
      start_frame: 140,
      end_frame: 228,
      actions: [],
      asset_paths: [mls],
      text_windows: [{kind: 'takeaway', text: 'Chưa thể làm căn cứ tự kiêng', claim_ids: ['C11'], exception_reason: null, start_frame: 140, end_frame: 228}],
    });
    const s20Scene = makeScene([s20Sh01, s20Sh02], {
      id: 'S20',
      duration_frames: 228,
      on_screen_text: 'Tách lịch nhịn ăn nghiên cứu với tự kiêng ở nhà',
      narration: 'Nhịn ăn đúng là đang được nghiên cứu cùng điều trị ung thư. Nhưng một lịch nhịn ăn ngắn hạn trong nghiên cứu chưa thể làm căn cứ cho chuyện tự kiêng hà khắc kéo dài ở nhà.',
      words: [
        {text: 'Nhịn', start_frame: 0, end_frame: 20},
        {text: 'ăn', start_frame: 20, end_frame: 40},
        {text: 'Nhưng', start_frame: 140, end_frame: 160},
        {text: 'một', start_frame: 160, end_frame: 180},
        {text: 'lịch', start_frame: 180, end_frame: 200},
      ],
      visual_assets: [
        {path: mls, role: 'whiteboard'},
        {path: 'assets/brand/thinking.png', role: 'mascot', pose: 'thinking'},
      ],
    });
    const htmlSh01 = renderScene(s20Scene, LAYOUTS.youtube_long, 70);
    const htmlSh02 = renderScene(s20Scene, LAYOUTS.youtube_long, 180);
    expect(htmlSh01).toContain('data-r5-component="KeyPointCard"');
    expect(htmlSh01).not.toContain(`static://${mls}`);
    expect(htmlSh02).toContain('data-r5-component="KeyPointCard"');
    expect(htmlSh02).not.toContain(`static://${mls}`);
    expect(htmlSh01).not.toEqual(htmlSh02);
  });

  it('syncs ScaleChain tier bar active highlight on the exact frame a matching diagram label appears (PYH-004 S05/S06)', () => {
    const extractActiveTierLabel = (html: string): string | null => {
      const m = html.match(/data-tier-active="true"[^>]*>([^<]+)<\/span>/);
      return m ? m[1] : null;
    };

    // S05_SH02: scale_bar has 3 tiers ("Gan → Nhánh vitamin C → Không cần enzyme"),
    // while this shot's 2 labels start at tier 1 ("Nhánh vitamin C" @ f=92) and tier 2 ("Không cần enzyme" @ f=203).
    const s05Sh02 = makeShotForComponent('ScaleChain', {
      id: 'S05_SH02',
      kind: 'mechanism',
      tier: 'Chuyển hóa',
      asset_paths: [],
      start_frame: 92,
      end_frame: 315,
      actions: [
        {actor: 'vitamin_c', compartment: 'gan', change: 'flow', outcome: 'oxalat', start_frame: 92, end_frame: 203},
        {actor: 'nhanh_khong_enzyme', compartment: 'gan', change: 'flow', outcome: 'oxalat', start_frame: 203, end_frame: 315},
      ],
      text_windows: [
        {kind: 'scale_bar', text: 'Gan → Nhánh vitamin C → Không cần enzyme', claim_ids: [], exception_reason: null, start_frame: 92, end_frame: 315},
        {kind: 'label', text: 'Nhánh vitamin C', claim_ids: [], exception_reason: null, start_frame: 92, end_frame: 203},
        {kind: 'label', text: 'Không cần enzyme', claim_ids: [], exception_reason: null, start_frame: 203, end_frame: 315},
      ],
    });
    const s05Scene = makeScene([s05Sh02], {
      id: 'S05',
      duration_frames: 315,
      visual: 'process_animation',
      anatomy: {subject: 'vitamin_c_transport' as const, state: 'normal' as const, severity: 0.2, motion: 'progressive'},
    });

    // At frame 92 (exact start of "Nhánh vitamin C"), tier bar must highlight "Nhánh vitamin C" (not "Gan").
    expect(extractActiveTierLabel(renderScene(s05Scene, LAYOUTS.youtube_long, 92))).toBe('Nhánh vitamin C');
    // At frame 203 (exact start of "Không cần enzyme"), tier bar must highlight "Không cần enzyme" (not "Nhánh vitamin C").
    expect(extractActiveTierLabel(renderScene(s05Scene, LAYOUTS.youtube_long, 203))).toBe('Không cần enzyme');

    // S06_SH01: scale_bar has 3 tiers ("Động mạch thận → Thận → Ống thận"),
    // labels jump from "Động mạch thận" (0..158) directly to "Ống thận" (158..297).
    const s06Sh01 = makeShotForComponent('ScaleChain', {
      id: 'S06_SH01',
      kind: 'mechanism',
      tier: 'Cơ quan',
      asset_paths: [],
      start_frame: 0,
      end_frame: 297,
      actions: [
        {actor: 'oxalat', compartment: 'than', change: 'flow', outcome: 'loc', start_frame: 0, end_frame: 158},
        {actor: 'ong_than', compartment: 'than', change: 'flow', outcome: 'loc', start_frame: 158, end_frame: 297},
      ],
      text_windows: [
        {kind: 'scale_bar', text: 'Động mạch thận → Thận → Ống thận', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 297},
        {kind: 'label', text: 'Động mạch thận', claim_ids: [], exception_reason: null, start_frame: 0, end_frame: 158},
        {kind: 'label', text: 'Ống thận', claim_ids: [], exception_reason: null, start_frame: 158, end_frame: 297},
      ],
    });
    const s06Scene = makeScene([s06Sh01], {
      id: 'S06',
      duration_frames: 297,
      visual: 'anatomy_animation',
      anatomy: {subject: 'renal_tubule_oxalate' as const, state: 'normal' as const, severity: 0.2, motion: 'progressive'},
    });

    expect(extractActiveTierLabel(renderScene(s06Scene, LAYOUTS.youtube_long, 0))).toBe('Động mạch thận');
    // At frame 158 (exact start of "Ống thận"), tier bar must highlight "Ống thận" (not "Thận").
    expect(extractActiveTierLabel(renderScene(s06Scene, LAYOUTS.youtube_long, 158))).toBe('Ống thận');
  });

  it('FX.20 Bug 4: rebalances short CreditCard (PYH-006 S89_SH03 ~1.9s) by borrowing from adjacent shots in the same scene without extending scene or hiding under brand_outro', () => {
    const duration = 255; // 8.5s (exact PYH-006 S89 duration)
    const creditText =
      'Hình y khoa: Servier Medical Art (CC BY 4.0, https://smart.servier.com/); NIAID Visual & Medical Arts (Public Domain, https://bioart.niaid.nih.gov/).';
    const rawShots: ResolvedR5Shot[] = [
      makeShotForComponent('StoryShot', {
        id: 'S89_SH01',
        start_frame: 0,
        end_frame: 76,
        asset_paths: [],
        actions: [],
        text_windows: [],
      }),
      makeShotForComponent('StoryShot', {
        id: 'S89_SH02',
        start_frame: 76,
        end_frame: 197,
        asset_paths: [],
        actions: [],
        text_windows: [],
      }),
      makeShotForComponent('CreditCard', {
        id: 'S89_SH03',
        kind: 'story',
        start_frame: 197,
        end_frame: duration, // originally only 58 frames (~1.93s) and buried under brand outro!
        actions: [],
        text_windows: [
          {kind: 'credit', text: creditText, claim_ids: [], exception_reason: null, start_frame: 197, end_frame: duration},
        ],
      }),
    ];

    const minFrames = computeCreditMinDurationFrames(rawShots[2]);
    expect(minFrames).toBeGreaterThanOrEqual(CREDIT_MIN_READ_SECONDS * 30);
    expect(minFrames).toBeLessThanOrEqual(CREDIT_MAX_READ_SECONDS * 30);

    const outroWindow = computeR5BrandOutroWindow(duration, rawShots);
    expect(outroWindow.holdFrames).toBeGreaterThanOrEqual(R5_BRAND_OUTRO_MIN_HOLD_FRAMES);

    const rebalanced = rebalanceCreditCardShots(rawShots, duration, true);
    expect(rebalanced[0].start_frame).toBe(0);
    expect(rebalanced[rebalanced.length - 1].end_frame).toBe(duration);
    // Adjacent shots stay contiguous and non-zero (>= 30 frames each)
    expect(rebalanced[0].end_frame - rebalanced[0].start_frame).toBeGreaterThanOrEqual(30);
    expect(rebalanced[1].end_frame - rebalanced[1].start_frame).toBeGreaterThanOrEqual(30);
    expect(rebalanced[1].start_frame).toBe(rebalanced[0].end_frame);
    expect(rebalanced[2].start_frame).toBe(rebalanced[1].end_frame);

    // CreditCard gets >= 3.5s unobstructed before R5BrandOutroCard begins!
    const visibleCreditFrames = outroWindow.brandStartFrame - rebalanced[2].start_frame;
    expect(visibleCreditFrames).toBeGreaterThanOrEqual(CREDIT_MIN_READ_SECONDS * 30);
    expect(rebalanced[2].text_windows[0].end_frame - rebalanced[2].text_windows[0].start_frame).toBeLessThanOrEqual(
      CREDIT_MAX_READ_SECONDS * 30,
    );

    const s89Scene = makeScene(rawShots, {
      id: 'S89',
      duration_frames: duration,
      visual: 'brand_outro',
      visual_assets: [
        {path: 'assets/brand/pyh-logo.svg', role: 'brand'},
        {path: 'assets/brand/thumbs_up.png', role: 'mascot', pose: 'thumbs_up'},
      ],
    });

    // Mid-credit frame renders CreditCard cleanly (NOT buried under R5BrandOutroCard).
    const midCreditFrame = Math.floor((rebalanced[2].start_frame + outroWindow.brandStartFrame) / 2);
    const creditHtml = renderScene(s89Scene, LAYOUTS.youtube_long, midCreditFrame);
    expect(creditHtml).toContain('data-r5-component="CreditCard"');
    expect(creditHtml).toContain('Nguồn hình ảnh khoa học');
    expect(creditHtml).not.toContain('data-r5-brand-outro="true"');

    // Final >= 2s still renders R5BrandOutroCard cleanly through the last frame.
    const tailHtml = renderScene(s89Scene, LAYOUTS.youtube_long, duration - 1);
    expect(tailHtml).toContain('data-r5-brand-outro="true"');
    expect(tailHtml).toContain(R5_BRAND_OUTRO_CHANNEL_NAME);

    // Non-outro scene with a short CreditCard borrows from its adjacent StoryShot without extending the scene.
    const nonOutroRebalanced = rebalanceCreditCardShots(
      [
        makeShotForComponent('StoryShot', {id: 'SH01', start_frame: 0, end_frame: 200, actions: []}),
        makeShotForComponent('CreditCard', {
          id: 'SH02',
          start_frame: 200,
          end_frame: 250,
          actions: [],
          text_windows: [{kind: 'credit', text: 'Servier Medical Art CC BY 4.0', claim_ids: [], exception_reason: null, start_frame: 200, end_frame: 250}],
        }),
      ],
      250,
      false,
    );
    expect(nonOutroRebalanced[1].end_frame).toBe(250);
    expect(nonOutroRebalanced[1].end_frame - nonOutroRebalanced[1].start_frame).toBeGreaterThanOrEqual(
      CREDIT_MIN_READ_SECONDS * 30,
    );
    expect(nonOutroRebalanced[0].end_frame).toBe(nonOutroRebalanced[1].start_frame);
  });
});
