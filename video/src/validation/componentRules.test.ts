import {describe, expect, it} from 'vitest';
import {
  ResolvedR5ShotSchema,
  type ResolvedR5Shot,
  type Scene,
} from '../types';
import {
  checkLiverLeakClock,
  checkR5Scene,
  checkShot,
  extractShotTiers,
  resolveAndCheckShotAssets,
  type AssetLike,
} from './componentRules';

const validAsset = (path = 'assets/medanim/sample-organ.svg'): AssetLike => ({
  id: 'asset-1',
  path,
  title: 'Synthetic organ',
  author: 'Fixture author',
  repository: 'servier',
  license: 'CC BY 4.0',
  license_url: 'https://creativecommons.org/licenses/by/4.0/',
  source_page: 'https://smart.servier.com/smart_image/cell/',
  sha256: 'a'.repeat(64),
});

const makeShot = (
  component: ResolvedR5Shot['component'],
  overrides: Partial<ResolvedR5Shot> = {},
): ResolvedR5Shot =>
  ResolvedR5ShotSchema.parse({
    id: `SH-${component}`,
    kind:
      component === 'CreditCard'
        ? 'credit'
        : component === 'TakeawayCard'
          ? 'recap'
          : component === 'VnLabSheet' || component === 'StoryShot' || component === 'MythOpener'
            ? 'story'
            : 'mechanism',
    tier: component === 'CreditCard' || component === 'StoryShot' || component === 'MythOpener' ? null : 'organ',
    component,
    asset_paths: component === 'MythOpener' ? [] : ['assets/medanim/sample-organ.svg'],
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
              kind: 'scale_bar',
              text: 'Cơ thể → Cơ quan → Tế bào',
              claim_ids: ['C01'],
              start_frame: 0,
              end_frame: 180,
            },
          ]
        : component === 'ZoomChain'
          ? [
              {
                kind: 'label',
                text: 'Vùng định vị A',
                claim_ids: ['C01'],
                start_frame: 0,
                end_frame: 180,
              },
            ]
          : component === 'TakeawayCard'
            ? [
                {
                  kind: 'takeaway',
                  text: 'Men gan phản ánh tổn thương tế bào',
                  claim_ids: ['C01'],
                  start_frame: 0,
                  end_frame: 180,
                },
              ]
            : component === 'VnLabSheet'
              ? [
                  {
                    kind: 'lab_sheet',
                    text: 'ALT | 240 | U/L | < 40 | H',
                    claim_ids: ['C01'],
                    start_frame: 0,
                    end_frame: 180,
                  },
                ]
              : component === 'ReferenceDistribution'
                ? [
                    {
                      kind: 'label',
                      text: 'Khoảng tham chiếu',
                      claim_ids: ['C01'],
                      start_frame: 0,
                      end_frame: 180,
                    },
                  ]
                : component === 'CreditCard'
                  ? [
                      {
                        kind: 'credit',
                        text: 'Servier · CC BY 4.0',
                        claim_ids: [],
                        start_frame: 0,
                        end_frame: 180,
                      },
                    ]
                  : component === 'MythOpener'
                    ? [
                        {
                          kind: 'label',
                          text: 'Nuốt than vào là hút sạch độc trong người',
                          claim_ids: [],
                          start_frame: 0,
                          end_frame: 180,
                        },
                      ]
                    : [],
    ...overrides,
  });

describe('componentRules.checkShot', () => {
  it('returns no issues for valid shots of every R5 component', () => {
    const components: ResolvedR5Shot['component'][] = [
      'ScaleChain',
      'ZoomChain',
      'TakeawayCard',
      'VnLabSheet',
      'ReferenceDistribution',
      'CreditCard',
      'R5LiverLeakSignature',
      'StoryShot',
      'MythOpener',
    ];
    for (const component of components) {
      const shot = makeShot(component);
      const issues = checkShot(shot, {
        sceneId: 'S01',
        allShots: [shot],
        r5Assets: [validAsset()],
        textWindows: shot.text_windows,
      });
      expect(issues, `expected valid shot for ${component}`).toEqual([]);
    }
  });

  it('flags ZoomChain missing tier, empty asset_paths, and missing landmark', () => {
    const missingTier = makeShot('ZoomChain', {tier: null});
    expect(
      checkShot(missingTier, {
        sceneId: 'S10',
        allShots: [missingTier],
        r5Assets: [validAsset()],
      }).map((i) => i.code),
    ).toContain('component.ZoomChain.missing_tier');

    const emptyAssets = makeShot('ZoomChain', {asset_paths: []});
    expect(
      checkShot(emptyAssets, {
        sceneId: 'S10',
        allShots: [emptyAssets],
        r5Assets: [],
      }).map((i) => i.code),
    ).toContain('component.ZoomChain.missing_asset_paths');

    const noLandmark = makeShot('ZoomChain', {text_windows: [], actions: []});
    expect(
      checkShot(noLandmark, {
        sceneId: 'S10',
        allShots: [noLandmark],
        r5Assets: [validAsset()],
      }).map((i) => i.code),
    ).toContain('component.ZoomChain.missing_landmark');
  });

  it('flags ScaleChain when both tier and scale_bar are absent', () => {
    const shot = makeShot('ScaleChain', {tier: null, text_windows: []});
    const issues = checkShot(shot, {
      sceneId: 'S11',
      allShots: [shot],
      r5Assets: [validAsset()],
    });
    expect(issues).toHaveLength(1);
    expect(issues[0]).toMatchObject({
      code: 'component.ScaleChain.missing_tier',
      scene_id: 'S11',
      shot_id: shot.id,
    });
  });

  it('flags TakeawayCard without takeaway or question text_window', () => {
    const shot = makeShot('TakeawayCard', {
      text_windows: [
        {
          kind: 'label',
          text: 'Only a label',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    const issues = checkShot(shot, {
      sceneId: 'S12',
      allShots: [shot],
      r5Assets: [validAsset()],
    });
    expect(issues).toHaveLength(1);
    expect(issues[0].code).toBe('component.TakeawayCard.missing_text_window');
  });

  it('flags CreditCard without used asset metadata (PYH-002 S43 case)', () => {
    const shot = makeShot('CreditCard', {id: 'S43_SH01', asset_paths: []});
    const issues = checkShot(shot, {
      sceneId: 'S43',
      allShots: [shot],
      r5Assets: [],
    });
    expect(issues).toHaveLength(1);
    expect(issues[0]).toMatchObject({
      code: 'component.CreditCard.missing_assets',
      scene_id: 'S43',
      shot_id: 'S43_SH01',
    });
  });

  it('flags R5LiverLeakSignature with <3 actions, invalid stageActions, or non-increasing start_frame', () => {
    const tooFew = makeShot('R5LiverLeakSignature', {
      actions: makeShot('R5LiverLeakSignature').actions.slice(0, 2),
    });
    expect(
      checkShot(tooFew, {sceneId: 'S14', allShots: [tooFew], r5Assets: [validAsset()]}).map(
        (i) => i.code,
      ),
    ).toContain('component.R5LiverLeakSignature.min_actions');

    const validLeak = makeShot('R5LiverLeakSignature');
    expect(
      checkLiverLeakClock('S14', validLeak, {intact: -1, membraneChange: 1, bloodLeak: 2}).issues.map(
        (i) => i.code,
      ),
    ).toContain('component.R5LiverLeakSignature.stage_action_out_of_range');

    expect(
      checkLiverLeakClock('S14', validLeak, {intact: 0, membraneChange: 1, bloodLeak: 1}).issues.map(
        (i) => i.code,
      ),
    ).toContain('component.R5LiverLeakSignature.stage_actions_duplicate');

    const tiedStarts = makeShot('R5LiverLeakSignature', {
      actions: [
        {...validLeak.actions[0], start_frame: 0, end_frame: 60},
        {...validLeak.actions[1], start_frame: 60, end_frame: 120},
        {...validLeak.actions[2], start_frame: 60, end_frame: 180},
      ],
    });
    expect(
      checkShot(tiedStarts, {sceneId: 'S14', allShots: [tiedStarts], r5Assets: [validAsset()]}).map(
        (i) => i.code,
      ),
    ).toContain('component.R5LiverLeakSignature.non_increasing_start_frame');
  });

  it('flags VnLabSheet missing rows, tab-delimited text, or missing analyte', () => {
    const emptyLab = makeShot('VnLabSheet', {text_windows: []});
    expect(
      checkShot(emptyLab, {sceneId: 'S15', allShots: [emptyLab], r5Assets: [validAsset()]}).map(
        (i) => i.code,
      ),
    ).toContain('component.VnLabSheet.missing_lab_rows');

    const missingAnalyte = makeShot('VnLabSheet', {
      text_windows: [
        {
          kind: 'lab_sheet',
          text: ' | 240 | U/L | < 40 | H',
          claim_ids: ['C01'],
          exception_reason: null,
          start_frame: 0,
          end_frame: 180,
        },
      ],
    });
    expect(
      checkShot(missingAnalyte, {
        sceneId: 'S15',
        allShots: [missingAnalyte],
        r5Assets: [validAsset()],
      }).map((i) => i.code),
    ).toContain('component.VnLabSheet.missing_analyte');
  });

  it('flags ReferenceDistribution without text_windows', () => {
    const shot = makeShot('ReferenceDistribution', {text_windows: []});
    const issues = checkShot(shot, {
      sceneId: 'S16',
      allShots: [shot],
      r5Assets: [validAsset()],
    });
    expect(issues).toHaveLength(1);
    expect(issues[0].code).toBe('component.ReferenceDistribution.missing_text_windows');
  });

  it('flags StoryShot without assets and without scene mascot, and passes with mascot', () => {
    const shot = makeShot('StoryShot', {asset_paths: []});
    const failed = checkShot(shot, {
      sceneId: 'S17',
      allShots: [shot],
      r5Assets: [],
      sceneVisualAssets: [],
    });
    expect(failed).toHaveLength(1);
    expect(failed[0].code).toBe('component.StoryShot.missing_asset_or_mascot');

    const passed = checkShot(shot, {
      sceneId: 'S17',
      allShots: [shot],
      r5Assets: [],
      sceneVisualAssets: [
        {path: 'assets/brand/mascot/explain.png', role: 'mascot', pose: 'explain'},
      ],
    });
    expect(passed).toEqual([]);
  });

  it.each([
    ['whiteboard', 'assets/r5/story.png', true],
    ['illustration', 'assets/r5/story.png', true],
    ['chart', 'assets/r5/story.png', false],
    ['whiteboard', 'assets/r5/story:broken.png', false],
  ] as const)('checks a StoryShot scene visual with role %s and path %s', (role, path, valid) => {
    const shot = makeShot('StoryShot', {asset_paths: []});
    const issues = checkShot(shot, {
      sceneId: 'S17',
      allShots: [shot],
      r5Assets: [],
      // The renderer also accepts the illustration alias in direct scene props.
      sceneVisualAssets: [{path, role}],
    });
    expect(issues.map(issue => issue.code)).toEqual(valid ? [] : ['component.StoryShot.missing_asset_or_mascot']);
  });

  it('resolves a scene illustration for a StoryShot without catalog metadata', () => {
    const path = 'assets/illustrations/clinic-visit-desk.png';
    const shot = {...makeShot('StoryShot'), asset_paths: [path]};
    expect(resolveAndCheckShotAssets('S01', shot, [], [{path, role: 'whiteboard'}]).issues).toEqual([]);
    expect(resolveAndCheckShotAssets('S01', shot, [], [{path, role: 'chart'}]).issues[0].code)
      .toBe('component.StoryShot.missing_asset_metadata');
  });

  it('checks shot asset metadata provenance and scene-level R5 rules', () => {
    const shot = makeShot('ZoomChain');
    const missingMeta = resolveAndCheckShotAssets('S20', shot, []);
    expect(missingMeta.issues[0].code).toBe('component.ZoomChain.missing_asset_metadata');

    const missingLicense = resolveAndCheckShotAssets('S20', shot, [
      {path: 'assets/medanim/sample-organ.svg', author: 'Fixture', license: ''},
    ]);
    expect(missingLicense.issues[0].code).toBe('component.ZoomChain.missing_asset_license');

    const scene: Scene = {
      id: 'S21',
      start_frame: 0,
      duration_frames: 180,
      narration: 'Test.',
      visual: 'whiteboard',
      visual_assets: [],
      resolved_shots: [],
    };
    expect(checkR5Scene(scene, []).map((i) => i.code)).toContain(
      'component.R5ShotScene.missing_resolved_shots',
    );
  });
});

describe('extractShotTiers', () => {
  it('localizes English tier codes to Vietnamese while preserving stable ids', () => {
    const physiologyShot = makeShot('ScaleChain', {id: 'SH01', tier: 'physiology', text_windows: []});
    const organShot = makeShot('ScaleChain', {id: 'SH02', tier: 'organ', text_windows: []});
    const pathwayShot = makeShot('ScaleChain', {id: 'SH03', tier: 'pathway', text_windows: []});
    const cellularShot = makeShot('ScaleChain', {id: 'SH04', tier: 'cellular', text_windows: []});

    const tiers = extractShotTiers(physiologyShot, [
      physiologyShot,
      organShot,
      pathwayShot,
      cellularShot,
    ]);

    expect(tiers).toEqual([
      {id: 'physiology', label: 'Sinh lý'},
      {id: 'organ', label: 'Cơ quan'},
      {id: 'pathway', label: 'Con đường chuyển hóa'},
      {id: 'cellular', label: 'Tế bào'},
    ]);
  });

  it('prioritizes storyboard Vietnamese scale_bar text_windows over fallback shot tiers', () => {
    const shot = makeShot('ScaleChain', {
      tier: 'organ',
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
    const otherShot = makeShot('ZoomChain', {id: 'SH02', tier: 'cellular', text_windows: []});

    const tiers = extractShotTiers(shot, [shot, otherShot]);

    expect(tiers).toEqual([
      {id: 'Cơ thể', label: 'Cơ thể'},
      {id: 'Thực quản', label: 'Thực quản'},
      {id: 'Thành thực quản', label: 'Thành thực quản'},
    ]);
  });

  it('flags MythOpener without a quote text_window and passes without assets or mascot', () => {
    const empty = makeShot('MythOpener', {asset_paths: [], text_windows: []});
    const failed = checkShot(empty, {
      sceneId: 'S01',
      allShots: [empty],
      r5Assets: [],
      sceneVisualAssets: [],
    });
    expect(failed.map((issue) => issue.code)).toEqual(['component.MythOpener.missing_quote']);

    const valid = makeShot('MythOpener', {asset_paths: []});
    const passed = checkShot(valid, {
      sceneId: 'S01',
      allShots: [valid],
      r5Assets: [],
      sceneVisualAssets: [],
    });
    expect(passed).toEqual([]);
  });
});
