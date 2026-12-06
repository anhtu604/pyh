import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {LAYOUTS, LayoutContext, type FrameLayout} from '../layout';
import {computeScaleChainAnatomyState} from '../components/r5/ScaleChain';
import {
  R5_COMPONENT_IDS,
  RenderInputSchema,
  ResolvedR5ShotSchema,
  type ResolvedR5Shot,
  type Scene,
} from '../types';
import {
  computeR5BrandOutroWindow,
  R5_BRAND_OUTRO_CHANNEL_NAME,
  R5_BRAND_OUTRO_MIN_HOLD_FRAMES,
  R5_COMPONENT_REGISTRY,
  R5_SHOT_CROSSFADE_FRAMES,
  R5ShotScene,
  resolveActiveR5Shot,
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
        : component === 'VnLabSheet' || component === 'StoryShot'
          ? 'story'
          : 'mechanism') as ResolvedR5Shot['kind'],
    tier: component === 'CreditCard' || component === 'StoryShot' ? null : 'organ',
    component,
    asset_paths:
      component === 'TakeawayCard'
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
    expect(outroHtml).toContain('data-story-credit="true"');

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

  it('renders the manifest illustration selected by the Python input for S01_SH04', async () => {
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
});
