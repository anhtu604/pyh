// @ts-expect-error @types/node is not installed in video workspace
import {execFileSync, spawnSync} from 'node:child_process';
// @ts-expect-error @types/node is not installed in video workspace
import fs from 'node:fs';
// @ts-expect-error @types/node is not installed in video workspace
import os from 'node:os';
// @ts-expect-error @types/node is not installed in video workspace
import path from 'node:path';
// @ts-expect-error @types/node is not installed in video workspace
import {fileURLToPath} from 'node:url';
import {describe, expect, it} from 'vitest';
import {validateRenderInput} from './validateRenderInput';

const makeValidR5Payload = () => ({
  schema_version: '1.0',
  title: 'Men gan cao',
  audio_file: 'audio/full.wav',
  quality_profile: 'r5_v1',
  format_profile: 'youtube_long',
  width: 1920,
  height: 1080,
  fps: 30,
  r5_contract: {
    questions: [
      {id: 'Q1', text: 'Men gan là gì?', hook_line_id: 'L01', answer_line_ids: ['L02']},
      {id: 'Q2', text: 'Khi nào cần khám?', hook_line_id: 'L03', answer_line_ids: ['L04']},
    ],
    blocks: [
      {
        id: 'B1',
        line_ids: ['L01', 'L02', 'L03', 'L04'],
        question_ids: ['Q1', 'Q2'],
        takeaway_line_id: 'L04',
        professional_update: true,
      },
    ],
  },
  r5_assets: [
    {
      id: 'asset-1',
      path: 'assets/medanim/sample-organ.svg',
      title: 'Gan người',
      author: 'Servier',
      repository: 'servier',
      license: 'CC BY 4.0',
      license_url: 'https://creativecommons.org/licenses/by/4.0/',
      source_page: 'https://smart.servier.com/smart_image/liver/',
      sha256: 'a'.repeat(64),
    },
  ],
  scenes: [
    {
      id: 'S01',
      start_frame: 0,
      duration_frames: 180,
      narration: 'Men gan nằm trong tế bào gan.',
      visual: 'whiteboard',
      visual_assets: [],
      resolved_shots: [
        {
          id: 'S01_SH01',
          kind: 'recap',
          tier: 'organ' as string | null,
          component: 'TakeawayCard',
          asset_paths: ['assets/medanim/sample-organ.svg'],
          question_ids: ['Q1'],
          start_frame: 0,
          end_frame: 180,
          actions: [],
          text_windows: [
            {
              kind: 'takeaway',
              text: 'Men gan phản ánh tổn thương tế bào',
              claim_ids: ['C01'],
              start_frame: 0,
              end_frame: 180,
            },
          ],
        },
      ],
    },
  ],
});

const SCRIPT_PATH = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../scripts/validate-render-input.ts',
);

describe('validateRenderInput', () => {
  it('returns ok: true and empty issues for a valid payload', () => {
    const result = validateRenderInput(makeValidR5Payload(), 'render-input.json');
    expect(result).toEqual({ok: true, issues: []});
  });

  it('reports zod.too_small with scene_id for source_card.year: 0', () => {
    const payload = {
      schema_version: '1.0',
      title: 'Test source card',
      audio_file: 'audio/full.wav',
      format_profile: 'youtube_long',
      width: 1920,
      height: 1080,
      fps: 30,
      scenes: [
        {
          id: 'S21',
          start_frame: 0,
          duration_frames: 120,
          narration: 'Theo hướng dẫn.',
          visual: 'source_card',
          claim_id: 'C01',
          source_marker: 'AASLD 2023',
          source_card: {
            source_id: 'SRC-1',
            title: 'Guideline',
            journal: '',
            year: 0,
            pmid: null,
            doi: null,
            interpretation: 'Khuyến cáo theo dõi.',
          },
          visual_assets: [],
        },
      ],
    };

    const result = validateRenderInput(payload, 'ch01.json');
    expect(result.ok).toBe(false);
    const yearIssue = result.issues.find((i) => i.path.includes('source_card.year'));
    expect(yearIssue).toBeDefined();
    expect(yearIssue).toMatchObject({
      file: 'ch01.json',
      scene_id: 'S21',
      shot_id: null,
      clip_id: null,
      code: 'zod.too_small',
    });
  });

  it('reports component.CreditCard.missing_assets when CreditCard has no asset metadata (PYH-002 S43)', () => {
    const payload = makeValidR5Payload();
    payload.r5_assets = [];
    payload.scenes = [
      {
        id: 'S43',
        start_frame: 0,
        duration_frames: 180,
        narration: 'Nguồn hình ảnh.',
        visual: 'whiteboard',
        visual_assets: [],
        resolved_shots: [
          {
            id: 'S43_SH01',
            kind: 'credit',
            tier: null,
            component: 'CreditCard',
            asset_paths: [],
            question_ids: ['Q2'],
            start_frame: 0,
            end_frame: 180,
            actions: [],
            text_windows: [
              {
                kind: 'credit',
                text: 'Nguồn hình minh họa',
                claim_ids: [],
                start_frame: 0,
                end_frame: 180,
              },
            ],
          },
        ],
      },
    ];

    const result = validateRenderInput(payload, 'pyh-002-ch06.json');
    expect(result.ok).toBe(false);
    expect(result.issues).toEqual([
      expect.objectContaining({
        file: 'pyh-002-ch06.json',
        scene_id: 'S43',
        shot_id: 'S43_SH01',
        clip_id: null,
        code: 'component.CreditCard.missing_assets',
      }),
    ]);
  });

  it('CLI exits 0 for valid file, 1 for invalid file, and 2 for unreadable file', () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pyh-validate-'));
    try {
      const validFile = path.join(tmpDir, 'valid.json');
      fs.writeFileSync(validFile, JSON.stringify(makeValidR5Payload()), 'utf8');

      const okStdout = execFileSync(
        'node',
        ['--experimental-strip-types', SCRIPT_PATH, validFile],
        {encoding: 'utf8'},
      );
      expect(JSON.parse(okStdout)).toEqual({ok: true, issues: []});

      const badPayload = makeValidR5Payload();
      badPayload.r5_assets = [];
      badPayload.scenes[0].resolved_shots[0].component = 'CreditCard';
      badPayload.scenes[0].resolved_shots[0].kind = 'credit';
      badPayload.scenes[0].resolved_shots[0].asset_paths = [];
      const badFile = path.join(tmpDir, 'bad.json');
      fs.writeFileSync(badFile, JSON.stringify(badPayload), 'utf8');

      const badRes = spawnSync(
        'node',
        ['--experimental-strip-types', SCRIPT_PATH, badFile],
        {encoding: 'utf8'},
      );
      expect(badRes.status).toBe(1);
      const badJson = JSON.parse(badRes.stdout);
      expect(badJson.ok).toBe(false);
      expect(badJson.issues[0].code).toBe('component.CreditCard.missing_assets');

      const missingFile = path.join(tmpDir, 'does-not-exist.json');
      const errRes = spawnSync(
        'node',
        ['--experimental-strip-types', SCRIPT_PATH, missingFile],
        {encoding: 'utf8'},
      );
      expect(errRes.status).toBe(2);
      const errJson = JSON.parse(errRes.stdout);
      expect(errJson.ok).toBe(false);
      expect(errJson.issues[0].file).toBe(missingFile);
    } finally {
      fs.rmSync(tmpDir, {recursive: true, force: true});
    }
  });

  it('validates vertical clip CTA duration bounds (900f ok, 5401f and 0-frame content rejected)', () => {
    const baseClip = {
      schema_version: '1.0',
      title: 'Short vertical clip',
      audio_file: 'audio/clips/CL01.wav',
      format_profile: 'vertical_clip',
      width: 1080,
      height: 1920,
      fps: 30,
      youtube_cta: {
        text: 'Xem thêm trên YouTube',
        mascot_path: 'clips/cta/welcome.svg',
        duration_frames: 90,
      },
    };
    const makeScene = (duration_frames: number) => ({
      id: 'S01',
      start_frame: 0,
      duration_frames,
      narration: 'Nội dung ngắn.',
      visual: 'whiteboard',
      visual_assets: [],
    });

    expect(
      validateRenderInput({...baseClip, scenes: [makeScene(810)]}, 'cl01-900.json'),
    ).toEqual({ok: true, issues: []});

    const tooLong = validateRenderInput({...baseClip, scenes: [makeScene(5311)]}, 'cl01-5401.json');
    expect(tooLong.ok).toBe(false);
    expect(tooLong.issues[0]?.message).toContain('CTA clip duration must be at most 180 s with non-empty content');

    const emptyContent = validateRenderInput({...baseClip, scenes: []}, 'cl01-empty.json');
    expect(emptyContent.ok).toBe(false);
    expect(emptyContent.issues[0]?.message).toContain('CTA clip duration must be at most 180 s with non-empty content');
  });

  it('accepts r5_v1 anatomy_3d scene without resolved_shots while keeping Zod anatomy3d validation', () => {
    const base = makeValidR5Payload();
    const anatomyScene = {
      id: 'S3D',
      start_frame: 180,
      duration_frames: 150,
      narration: 'Đây là hình minh họa lá gan.',
      visual: 'anatomy_3d' as const,
      visual_assets: [],
      anatomy3d: {
        clipSrc: 'anatomy3d/S3D.mp4',
        anchors: {
          fps: 30,
          width: 1920,
          height: 1080,
          frames: {'1': {liver: [960, 540]}},
        },
        zoomChain: ['Gan'],
        zoomSteps: [{fromFrame: 0, tier: 'Gan'}],
        labels: [{anchor: 'liver', text: 'Gan', fromFrame: 0, toFrame: 149}],
      },
    };

    const validResult = validateRenderInput(
      {...base, scenes: [...base.scenes, anatomyScene]},
      'r5-anatomy3d.json',
    );
    expect(validResult).toEqual({ok: true, issues: []});

    const missingMetadata = validateRenderInput(
      {
        ...base,
        scenes: [
          ...base.scenes,
          {
            id: 'S3D',
            start_frame: 180,
            duration_frames: 150,
            narration: 'Đây là hình minh họa lá gan.',
            visual: 'anatomy_3d',
            visual_assets: [],
          },
        ],
      },
      'r5-anatomy3d-missing.json',
    );
    expect(missingMetadata.ok).toBe(false);
    expect(missingMetadata.issues).toContainEqual(
      expect.objectContaining({
        file: 'r5-anatomy3d-missing.json',
        path: 'scenes.1.anatomy3d',
        scene_id: 'S3D',
        shot_id: null,
        code: 'zod.custom',
      }),
    );
  });

  it('validates vertical_full R5 render inputs at 1080x1920 over 180 s and rejects wrong dimensions', () => {
    const payload = {
      ...makeValidR5Payload(),
      format_profile: 'vertical_full',
      width: 1080,
      height: 1920,
    };
    expect(validateRenderInput(payload, 'tiktok-full.json')).toEqual({ok: true, issues: []});

    const badSize = {...payload, width: 1920, height: 1080};
    const badResult = validateRenderInput(badSize, 'tiktok-full-bad.json');
    expect(badResult.ok).toBe(false);
    expect(badResult.issues[0]?.message).toMatch(/vertical_full requires 1080x1920/);
  });

  it('FX.30: flags credit text_window on non-CreditCard component and mascot on non-mascot vertical/anatomy_3d scenes', () => {
    // 1) Credit text_window declared on StoryShot (does not render credit) -> rejected early.
    const creditOnStory = makeValidR5Payload();
    creditOnStory.scenes[0].resolved_shots = [
      {
        id: 'S01_SH01',
        kind: 'story',
        tier: null,
        component: 'StoryShot',
        asset_paths: ['assets/medanim/sample-organ.svg'],
        question_ids: ['Q1'],
        start_frame: 0,
        end_frame: 180,
        actions: [],
        text_windows: [
          {
            kind: 'credit',
            text: 'Servier Medical Art (CC BY 4.0)',
            claim_ids: [],
            start_frame: 0,
            end_frame: 180,
          },
        ],
      },
    ];
    const creditResult = validateRenderInput(creditOnStory, 'credit-on-story.json');
    expect(creditResult.ok).toBe(false);
    expect(creditResult.issues).toContainEqual(
      expect.objectContaining({
        scene_id: 'S01',
        shot_id: 'S01_SH01',
        code: 'component.credit.unsupported_component',
      }),
    );

    // 2) Vertical R5 scene declaring role="mascot" when only ZoomChain shots exist -> rejected early.
    const mascotOnVerticalZoom = {
      ...makeValidR5Payload(),
      format_profile: 'vertical_clip',
      width: 1080,
      height: 1920,
      scenes: [
        {
          id: 'S10',
          start_frame: 0,
          duration_frames: 180,
          narration: 'Zoom vào cơ quan.',
          visual: 'whiteboard',
          visual_assets: [
            {path: 'assets/brand/point_up.png', role: 'mascot', pose: 'point_up'},
          ],
          resolved_shots: [
            {
              id: 'S10_SH01',
              kind: 'mechanism',
              tier: 'organ',
              component: 'ZoomChain',
              asset_paths: ['assets/medanim/sample-organ.svg'],
              question_ids: ['Q1'],
              start_frame: 0,
              end_frame: 180,
              actions: [],
              text_windows: [
                {kind: 'label', text: 'Gan', claim_ids: ['C01'], start_frame: 0, end_frame: 180},
              ],
            },
          ],
        },
      ],
    };
    const verticalMascotResult = validateRenderInput(mascotOnVerticalZoom, 'vertical-mascot-zoom.json');
    expect(verticalMascotResult.ok).toBe(false);
    expect(verticalMascotResult.issues).toContainEqual(
      expect.objectContaining({
        scene_id: 'S10',
        shot_id: 'S10_SH01',
        code: 'component.mascot.unsupported_scene',
      }),
    );

    // 3) anatomy_3d scene declaring role="mascot" -> rejected early (Anatomy3DScene never renders mascot).
    const mascotOn3d = {
      ...makeValidR5Payload(),
      scenes: [
        {
          id: 'S3D',
          start_frame: 0,
          duration_frames: 150,
          narration: 'Hình 3D lá gan.',
          visual: 'anatomy_3d',
          visual_assets: [
            {path: 'assets/brand/point_up.png', role: 'mascot', pose: 'point_up'},
          ],
          anatomy3d: {
            clipSrc: 'anatomy3d/S3D.mp4',
            anchors: {
              fps: 30,
              width: 1920,
              height: 1080,
              frames: {'1': {liver: [960, 540]}},
            },
            zoomChain: ['Gan'],
            zoomSteps: [{fromFrame: 0, tier: 'Gan'}],
            labels: [{anchor: 'liver', text: 'Gan', fromFrame: 0, toFrame: 149}],
          },
        },
      ],
    };
    const anatomy3dMascotResult = validateRenderInput(mascotOn3d, 'anatomy3d-mascot.json');
    expect(anatomy3dMascotResult.ok).toBe(false);
    expect(anatomy3dMascotResult.issues).toContainEqual(
      expect.objectContaining({
        scene_id: 'S3D',
        code: 'component.mascot.unsupported_scene',
      }),
    );
  });
});
