import type {z} from 'zod';
import {isVerticalFormat, type FormatProfile} from '../format';
import {localizeTierLabel} from '../components/r5/tierLabels';
import {
  R5_COMPONENT_IDS,
  R5RevisionAssetSchema,
  type ResolvedR5Shot,
  type Scene,
} from '../types';

export type RuleIssue = {
  code: string;
  message: string;
  scene_id: string;
  shot_id: string;
};

// Match TakeawayCard's path rule without loading a TSX module in the headless validator.
const SAFE_RELATIVE_ASSET_PATH =
  /^(?!\.?\/?$)(?![A-Za-z]:)(?!\/)(?!.*\\)(?!.*(?:^|\/)\.\.(?:\/|$))[^\s:]+$/;

export type AssetLike = {
  path: string;
  license?: string;
  [key: string]: unknown;
};

export type ResolvedRevisionAsset = z.output<typeof R5RevisionAssetSchema> & {
  name: string;
};

export type LeakStageActions = {
  intact: number;
  membraneChange: number;
  bloodLeak: number;
};

export type ResolvedLeakAction = ResolvedR5Shot['actions'][number];

export type ScaleTierEntry = {
  id: string;
  label: string;
};

export type CheckShotContext = {
  sceneId: string;
  allShots?: readonly ResolvedR5Shot[];
  r5Assets: readonly AssetLike[];
  sceneVisualAssets?: ReadonlyArray<Omit<NonNullable<Scene['visual_assets']>[number], 'role'> & {role: string}>;
  textWindows?: readonly ResolvedR5Shot['text_windows'][number][];
  stageActions?: LeakStageActions;
};

const R5_COMPONENT_ID_SET: ReadonlySet<string> = new Set(R5_COMPONENT_IDS);

const isStageVisual = ({role, path}: {role: string; path: string}): boolean =>
  (role === 'whiteboard' || role === 'illustration') && SAFE_RELATIVE_ASSET_PATH.test(path);

export const resolveStageVisualPath = (
  shot: ResolvedR5Shot,
  sceneAssets: CheckShotContext['sceneVisualAssets'] = [],
): string | undefined => {
  const eligible = sceneAssets.filter(isStageVisual);
  return shot.asset_paths.length
    ? shot.asset_paths.find((path) => eligible.some((asset) => asset.path === path))
    : eligible[0]?.path;
};

const usesStageVisual = (shot: ResolvedR5Shot): boolean =>
  shot.kind !== 'mechanism' && (shot.component === 'StoryShot' || shot.component === 'TakeawayCard');

export const extractShotTiers = (
  shot: ResolvedR5Shot,
  allShots: readonly ResolvedR5Shot[],
): ScaleTierEntry[] => {
  const barWindows = shot.text_windows.filter((w) => w.kind === 'scale_bar');
  if (barWindows.length > 0) {
    const parsed: ScaleTierEntry[] = [];
    const seen = new Set<string>();
    for (const win of barWindows) {
      const parts = win.text
        .split(/\s*(?:→|->)\s*/)
        .map((p) => p.trim())
        .filter(Boolean);
      for (const part of parts) {
        if (!seen.has(part)) {
          seen.add(part);
          parsed.push({id: part, label: localizeTierLabel(part)});
        }
      }
    }
    if (parsed.length > 0) return parsed;
  }

  const seen = new Set<string>();
  const tiers: ScaleTierEntry[] = [];
  for (const s of allShots) {
    if (s.tier && !seen.has(s.tier)) {
      seen.add(s.tier);
      tiers.push({id: s.tier, label: localizeTierLabel(s.tier)});
    }
  }
  return tiers;
};

/**
 * Pure asset provenance resolution and validation extracted from R5ShotScene.tsx:60-76.
 */
export const resolveAndCheckShotAssets = (
  sceneId: string,
  shot: ResolvedR5Shot,
  provided?: readonly AssetLike[],
  sceneAssets?: CheckShotContext['sceneVisualAssets'],
): {assets: ResolvedRevisionAsset[]; issues: RuleIssue[]} => {
  const byPath = new Map((provided ?? []).map((a) => [a.path, a]));
  const paths = shot.asset_paths.length
    ? shot.asset_paths
    : shot.component === 'CreditCard'
      ? [...byPath.keys()]
      : [];
  const assets: ResolvedRevisionAsset[] = [];
  const issues: RuleIssue[] = [];

  const scenePaths = usesStageVisual(shot)
    ? (sceneAssets ?? []).filter(isStageVisual).map((asset) => asset.path)
    : [];
  for (const path of paths) {
    const asset = byPath.get(path);
    if (!asset) {
      if (scenePaths.includes(path)) continue;
      issues.push({
        code: `component.${shot.component}.missing_asset_metadata`,
        message: `asset ${path}: missing metadata`,
        scene_id: sceneId,
        shot_id: shot.id,
      });
      continue;
    }
    if (!asset.license?.trim()) {
      issues.push({
        code: `component.${shot.component}.missing_asset_license`,
        message: `asset ${path}: missing license`,
        scene_id: sceneId,
        shot_id: shot.id,
      });
      continue;
    }
    const parsed = R5RevisionAssetSchema.safeParse(asset);
    if (!parsed.success) {
      issues.push({
        code: `component.${shot.component}.invalid_asset_metadata`,
        message: `asset ${path}: invalid metadata/license`,
        scene_id: sceneId,
        shot_id: shot.id,
      });
      continue;
    }
    assets.push({...parsed.data, name: parsed.data.title});
  }

  return {assets, issues};
};

/**
 * Pure action-clock validation extracted from R5LiverLeakSignature.tsx:161-207.
 */
export const checkLiverLeakClock = (
  sceneId: string,
  shot: ResolvedR5Shot,
  stageActions?: LeakStageActions,
): {
  issues: RuleIssue[];
  stages?: {
    intactAction: ResolvedLeakAction;
    membraneAction: ResolvedLeakAction;
    leakAction: ResolvedLeakAction;
  };
} => {
  const {actions} = shot;
  if (actions.length < 3) {
    return {
      issues: [
        {
          code: 'component.R5LiverLeakSignature.min_actions',
          message: `R5LiverLeakSignature (${shot.id}) requires at least 3 resolved actions, got ${actions.length}`,
          scene_id: sceneId,
          shot_id: shot.id,
        },
      ],
    };
  }

  let intactAction: ResolvedLeakAction;
  let membraneAction: ResolvedLeakAction;
  let leakAction: ResolvedLeakAction;

  if (stageActions) {
    const indices = [stageActions.intact, stageActions.membraneChange, stageActions.bloodLeak];
    for (const idx of indices) {
      if (!Number.isInteger(idx) || idx < 0 || idx >= actions.length) {
        return {
          issues: [
            {
              code: 'component.R5LiverLeakSignature.stage_action_out_of_range',
              message: `R5LiverLeakSignature (${shot.id}) stageActions index ${idx} is out of range [0..${actions.length - 1}]`,
              scene_id: sceneId,
              shot_id: shot.id,
            },
          ],
        };
      }
    }
    if (new Set(indices).size !== 3) {
      return {
        issues: [
          {
            code: 'component.R5LiverLeakSignature.stage_actions_duplicate',
            message: `R5LiverLeakSignature (${shot.id}) stageActions indices must be distinct`,
            scene_id: sceneId,
            shot_id: shot.id,
          },
        ],
      };
    }
    intactAction = actions[stageActions.intact];
    membraneAction = actions[stageActions.membraneChange];
    leakAction = actions[stageActions.bloodLeak];
  } else {
    const sorted = [...actions].sort((a, b) => a.start_frame - b.start_frame);
    [intactAction, membraneAction, leakAction] = sorted;
  }

  if (
    !(
      intactAction.start_frame < membraneAction.start_frame &&
      membraneAction.start_frame < leakAction.start_frame
    )
  ) {
    return {
      issues: [
        {
          code: 'component.R5LiverLeakSignature.non_increasing_start_frame',
          message: `R5LiverLeakSignature (${shot.id}) stage actions must have strictly increasing start_frame (${intactAction.start_frame}, ${membraneAction.start_frame}, ${leakAction.start_frame})`,
          scene_id: sceneId,
          shot_id: shot.id,
        },
      ],
    };
  }

  return {
    issues: [],
    stages: {intactAction, membraneAction, leakAction},
  };
};

/**
 * Pure per-component shot rule checker shared by R5ShotScene and render-input validation.
 * Mirrors every component-level failShot condition in R5ShotScene.tsx and R5LiverLeakSignature.tsx.
 */
export const checkShot = (
  shot: ResolvedR5Shot,
  ctx: CheckShotContext,
): RuleIssue[] => {
  const issues: RuleIssue[] = [];
  const textWindows = ctx.textWindows ?? shot.text_windows;
  const allShots = ctx.allShots ?? [shot];
  const push = (code: string, message: string): void => {
    issues.push({code, message, scene_id: ctx.sceneId, shot_id: shot.id});
  };

  switch (shot.component) {
    case 'ScaleChain': {
      const tiers = extractShotTiers({...shot, text_windows: [...textWindows]}, allShots);
      if (tiers.length === 0) {
        push(
          'component.ScaleChain.missing_tier',
          'ScaleChain requires a non-null tier or scale_bar text_window',
        );
      }
      break;
    }

    case 'ZoomChain': {
      if (!shot.tier) {
        push('component.ZoomChain.missing_tier', 'ZoomChain requires shot.tier');
      }
      if (shot.asset_paths.length === 0) {
        push(
          'component.ZoomChain.missing_asset_paths',
          'ZoomChain requires at least one licensed asset_path',
        );
      }
      const labelWindows = textWindows.filter((w) => w.kind === 'label');
      if (labelWindows.length === 0 && shot.actions.length === 0) {
        push(
          'component.ZoomChain.missing_landmark',
          'ZoomChain requires at least one label text_window or action positioning landmark',
        );
      }
      break;
    }

    case 'TakeawayCard': {
      const candidates = textWindows.filter(
        (w) => w.kind === 'takeaway' || w.kind === 'question',
      );
      if (candidates.length === 0) {
        push(
          'component.TakeawayCard.missing_text_window',
          'TakeawayCard requires a takeaway or question text_window',
        );
      }
      break;
    }

    case 'VnLabSheet': {
      const windows = textWindows.filter(
        (w) => w.kind === 'lab_sheet' || w.kind === 'table',
      );
      if (windows.length === 0) {
        push(
          'component.VnLabSheet.missing_lab_rows',
          'VnLabSheet requires at least one lab_sheet or table text_window',
        );
      } else {
        windows.forEach((win, idx) => {
          if (win.text.includes('\t')) {
            push(
              'component.VnLabSheet.tab_delimited_text',
              'VnLabSheet forbids tab-delimited text',
            );
          }
          const analyte = win.text.split('|')[0]?.trim() || '';
          if (!analyte) {
            push(
              'component.VnLabSheet.missing_analyte',
              `VnLabSheet row ${idx} is missing analyte label`,
            );
          }
        });
      }
      break;
    }

    case 'ReferenceDistribution': {
      if (textWindows.length === 0) {
        push(
          'component.ReferenceDistribution.missing_text_windows',
          'ReferenceDistribution requires text_windows; action outcomes are internal ids',
        );
      }
      break;
    }

    case 'CreditCard': {
      if (ctx.r5Assets.length === 0) {
        push(
          'component.CreditCard.missing_assets',
          'CreditCard requires used asset metadata',
        );
      }
      break;
    }

    case 'R5LiverLeakSignature': {
      const checked = checkLiverLeakClock(ctx.sceneId, shot, ctx.stageActions);
      issues.push(...checked.issues);
      break;
    }

    case 'StoryShot': {
      const sceneAssets = ctx.sceneVisualAssets ?? [];
      const hasMascot = sceneAssets.some((asset) => asset.role === 'mascot');
      const hasSceneIllustration = Boolean(resolveStageVisualPath(shot, sceneAssets));
      if (ctx.r5Assets.length === 0 && !hasMascot && !hasSceneIllustration) {
        push(
          'component.StoryShot.missing_asset_or_mascot',
          'StoryShot requires at least one licensed asset_path or a scene mascot or illustration',
        );
      }
      break;
    }

    case 'MythOpener': {
      const hasQuote = textWindows.some((w) => {
        if (w.kind === 'credit' || w.kind === 'scale_bar') return false;
        let text = w.text.trim();
        if (
          text.length >= 2 &&
          ((text.startsWith('“') && text.endsWith('”')) ||
            (text.startsWith('"') && text.endsWith('"')) ||
            (text.startsWith('«') && text.endsWith('»')))
        ) {
          text = text.slice(1, -1).trim();
        }
        return text.length > 0;
      });
      if (!hasQuote) {
        push(
          'component.MythOpener.missing_quote',
          'MythOpener requires a non-empty text_window containing the quoted folk myth',
        );
      }
      break;
    }
  }

  return issues;
};

type RawResolvedShot = NonNullable<Scene['resolved_shots']>[number];

const normalizeShot = (raw: RawResolvedShot): ResolvedR5Shot => ({
  ...raw,
  long_shot_reason: raw.long_shot_reason ?? null,
  text_windows: raw.text_windows.map((w) => ({
    ...w,
    claim_ids: w.claim_ids ?? [],
    exception_reason: w.exception_reason ?? null,
  })),
});

/**
 * Scene-level + per-shot R5 validation mirroring resolveActiveR5Shot and R5ShotScene renderers.
 */
export const checkR5Scene = (
  scene: Scene,
  r5Assets?: readonly AssetLike[],
): RuleIssue[] => {
  const issues: RuleIssue[] = [];

  const hasTabEntrance = scene.entrances?.some((row) => row.text.includes('\t')) ?? false;
  const hasTabText = scene.on_screen_text?.includes('\t') ?? false;
  if (hasTabEntrance || hasTabText) {
    issues.push({
      code: 'component.R5ShotScene.tab_layout',
      message: `R5 scene ${scene.id} forbids implicit tab layout; declare an explicit VnLabSheet shot instead`,
      scene_id: scene.id,
      shot_id: '',
    });
  }

  const rawShots = scene.resolved_shots;
  if (!rawShots || rawShots.length === 0) {
    issues.push({
      code: 'component.R5ShotScene.missing_resolved_shots',
      message: `R5ShotScene (${scene.id}): missing resolved_shots`,
      scene_id: scene.id,
      shot_id: '',
    });
    return issues;
  }

  const shots = rawShots.map(normalizeShot);

  for (let i = 0; i < shots.length; i++) {
    const shot = shots[i];
    if (!R5_COMPONENT_ID_SET.has(shot.component)) {
      issues.push({
        code: 'component.R5ShotScene.unknown_component',
        message: `unknown R5 component "${String(shot.component)}"`,
        scene_id: scene.id,
        shot_id: shot.id,
      });
      continue;
    }
    if (shot.end_frame <= shot.start_frame || shot.start_frame < 0) {
      issues.push({
        code: 'component.R5ShotScene.invalid_frame_interval',
        message: `invalid frame interval [${shot.start_frame}, ${shot.end_frame})`,
        scene_id: scene.id,
        shot_id: shot.id,
      });
    }
    if (i > 0 && shot.start_frame < shots[i - 1].end_frame) {
      issues.push({
        code: 'component.R5ShotScene.overlapping_shot',
        message: `overlapping shot interval [${shot.start_frame}, ${shot.end_frame}) after ${shots[i - 1].id}`,
        scene_id: scene.id,
        shot_id: shot.id,
      });
    }
    for (const win of shot.text_windows) {
      if (win.text.includes('\t')) {
        issues.push({
          code: 'component.R5ShotScene.tab_in_text_window',
          message: 'R5 text_window forbids tab layout',
          scene_id: scene.id,
          shot_id: shot.id,
        });
      }
    }

    const assetCheck = resolveAndCheckShotAssets(scene.id, shot, r5Assets, scene.visual_assets);
    issues.push(...assetCheck.issues);
    issues.push(
      ...checkShot(shot, {
        sceneId: scene.id,
        allShots: shots,
        r5Assets: assetCheck.assets,
        sceneVisualAssets: scene.visual_assets,
        textWindows: shot.text_windows,
      }),
    );
  }

  return issues;
};

const NEVER_RENDERS_MASCOT_COMPONENTS: ReadonlySet<string> = new Set([
  'ZoomChain',
  'VnLabSheet',
  'R5LiverLeakSignature',
  'MythOpener',
  'CreditCard',
]);

const shotCannotRenderMascot = (scene: Scene, shot: ResolvedR5Shot): boolean => {
  if (NEVER_RENDERS_MASCOT_COMPONENTS.has(shot.component)) {
    return true;
  }
  if (
    shot.component === 'ScaleChain' &&
    scene.anatomy != null &&
    shot.text_windows.some((w) => w.kind === 'scale_bar')
  ) {
    return true;
  }
  return false;
};

/**
 * FX.30 early renderability check: flags storyboard declarations whose target component
 * cannot render them (credit text_windows on non-CreditCard shots, or mascot visual_assets
 * on anatomy_3d / non-mascot vertical R5 scenes) before Remotion renders.
 */
export const checkSceneRenderCapabilities = (
  scene: Scene,
  formatProfile: FormatProfile,
  qualityProfile: 'r5_v1' | null | undefined,
): RuleIssue[] => {
  const issues: RuleIssue[] = [];
  const hasMascot = (scene.visual_assets ?? []).some((asset) => asset.role === 'mascot');

  if (hasMascot && scene.visual === 'anatomy_3d') {
    issues.push({
      code: 'component.mascot.unsupported_scene',
      message: `Scene ${scene.id} declares a mascot asset on anatomy_3d, which does not render mascot overlays`,
      scene_id: scene.id,
      shot_id: '',
    });
  }

  if (qualityProfile !== 'r5_v1' || scene.visual === 'anatomy_3d') {
    return issues;
  }

  const shots = (scene.resolved_shots ?? []).map(normalizeShot);
  for (const shot of shots) {
    const hasCreditWindow = shot.text_windows.some((w) => w.kind === 'credit');
    if (hasCreditWindow && shot.component !== 'CreditCard') {
      issues.push({
        code: 'component.credit.unsupported_component',
        message: `Shot ${shot.id} declares a credit text_window on ${shot.component}, which does not render credit attribution; use CreditCard`,
        scene_id: scene.id,
        shot_id: shot.id,
      });
    }
  }

  if (
    hasMascot &&
    isVerticalFormat(formatProfile) &&
    scene.visual !== 'brand_outro' &&
    shots.length > 0 &&
    shots.every((shot) => shotCannotRenderMascot(scene, shot))
  ) {
    const components = [...new Set(shots.map((s) => s.component))].join(', ');
    issues.push({
      code: 'component.mascot.unsupported_scene',
      message: `Scene ${scene.id} declares a mascot asset on ${formatProfile}, but none of its target components (${components}) render mascots`,
      scene_id: scene.id,
      shot_id: shots[0].id,
    });
  }

  return issues;
};
