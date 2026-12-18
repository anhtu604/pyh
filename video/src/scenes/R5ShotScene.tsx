import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../fonts';
import {assertNoR5TabLayout} from '../components/AuthoredPanels';
import {Captions, shouldRenderCaptions} from '../components/Captions';
import {
  buildCreditSummaryLine,
  computeCreditMinDurationFrames,
  CREDIT_MAX_PAGE_FRAMES,
  CREDIT_MIN_ADJACENT_SHOT_FRAMES,
  CreditCard,
  extractCreditWindowTexts,
} from '../components/r5/CreditCard';
import {
  resolveScaleChainDiagram,
  type R5MechanismDiagramId,
} from '../anatomy/registry';
import {
  buildKeyPointCardModel,
  isCompleteKeyPoint,
  KeyPointCard,
  type KeyPointItem,
} from '../components/r5/KeyPointCard';
import {
  extractShotAlignedSentence,
  parseForestPlotSpec,
  parseVennOverlapSpec,
  ReferenceDistribution,
  selectReferenceDistributionMode,
  type DistributionBand,
  type DistributionMarker,
  type DistributionPoint,
} from '../components/r5/ReferenceDistribution';
import {
  isPortraitLayout,
  R5_PALETTE,
  r5EaseOut,
  r5PortraitContentBottom,
  ScaleChain,
  type R5RevisionAsset,
  type ScaleTier,
} from '../components/r5/ScaleChain';
import {
  StoryShot,
  type StoryShotBrandAsset,
  type StoryShotMascot,
  type StoryShotSceneVisual,
} from '../components/r5/StoryShot';
import {MythOpener} from '../components/r5/MythOpener';
import {
  isValidRelativeAssetPath,
  TakeawayCard,
  type TakeawayMascotConfig,
  type TakeawayStageVisual,
} from '../components/r5/TakeawayCard';
import {VnLabSheet, type VnLabRow} from '../components/r5/VnLabSheet';
import {localizeTierLabel, resolveApprovedTierLabel} from '../components/r5/tierLabels';
import {
  ZoomChain,
  type ZoomAnchor,
  type ZoomBodyOrientation,
  type ZoomLandmark,
  type ZoomPairedPanel,
} from '../components/r5/ZoomChain';
import {shortsContentSafeBox, useLayout, type Box, type FrameLayout} from '../layout';
import {
  R5LiverLeakSignature,
  type R5LeakStageActions,
} from '../medanim/R5LiverLeakSignature';
import type {SceneTransitionProps} from '../motion/sceneEnvelope';
import {
  R5_COMPONENT_IDS,
  type R5Contract,
  type ResolvedR5Shot,
  type Scene,
} from '../types';
import {
  checkShot,
  extractShotTiers,
  resolveAndCheckShotAssets,
  resolveStageVisualPath,
} from '../validation/componentRules';

export type R5ComponentId = (typeof R5_COMPONENT_IDS)[number];

export type R5ShotRenderContext = {
  scene: Scene;
  shot: ResolvedR5Shot;
  previousShot: ResolvedR5Shot | null;
  nextShot: ResolvedR5Shot | null;
  allShots: readonly ResolvedR5Shot[];
  layout: FrameLayout;
  frame: number;
  assets: readonly R5RevisionAsset[];
  providedAssets?: readonly R5RevisionAsset[];
  creditAssets?: readonly R5RevisionAsset[];
  r5Contract?: R5Contract | null;
  stageActions?: R5LeakStageActions;
  suppressedIllustrationPaths?: ReadonlySet<string>;
  intraSceneSuppressedByShot?: ReadonlyMap<string, string>;
};

const NON_ANATOMY_ILLUSTRATION_PREFIX = 'assets/illustrations/';

/**
 * Weak FLUX illustrations that remain blocked after 2 candidate rounds fall back cleanly
 * to PYH-003 KeyPointCards with approved text instead of rendering subpar imagery.
 */
export const FALLBACK_KEYPOINT_ILLUSTRATION_PATHS: ReadonlySet<string> = new Set([
  'assets/illustrations/medical-literature-stack.png',
]);

const normalizeSceneText = (value: string | null | undefined): string =>
  (value ?? '').replace(/\s+/g, ' ').trim();

const shotPrimaryIllusPath = (scene: Scene, shot: ResolvedR5Shot): string | null => {
  const fromShot = shot.asset_paths.find((p) => p.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX));
  if (fromShot) return fromShot;
  const fromScene = resolveStageVisualPath(shot, scene.visual_assets);
  return fromScene && fromScene.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX) ? fromScene : null;
};

/**
 * Computes per-shot illustration suppression within a single scene so repeated or
 * question-misaligned PNG appearances become PYH-003 KeyPointCards while letting a
 * clean first-appearance StoryShot (e.g., S02_SH04 meal visual) stay intact.
 */
export const computeIntraSceneSuppressedMap = (
  scene: Scene,
  shots: readonly ResolvedR5Shot[],
  crossSceneSuppressed?: ReadonlySet<string>,
): Map<string, string> => {
  const suppressed = new Map<string, string>();
  const committedNonQuestionPaths = new Set<string>();
  const questionHookCountByPath = new Map<string, number>();

  for (const s of shots) {
    if (s.component === 'TakeawayCard' && s.text_windows.some((w) => w.kind === 'question')) {
      const p = shotPrimaryIllusPath(scene, s);
      if (p) {
        questionHookCountByPath.set(p, (questionHookCountByPath.get(p) ?? 0) + 1);
      }
    }
  }

  for (let i = 0; i < shots.length; i += 1) {
    const s = shots[i];
    if (s.component !== 'StoryShot' && s.component !== 'TakeawayCard') continue;
    const illusPath = shotPrimaryIllusPath(scene, s);
    if (!illusPath) continue;

    if (
      crossSceneSuppressed?.has(illusPath) ||
      FALLBACK_KEYPOINT_ILLUSTRATION_PATHS.has(illusPath)
    ) {
      suppressed.set(s.id, illusPath);
      continue;
    }

    const isQuestionTakeaway =
      s.component === 'TakeawayCard' && s.text_windows.some((w) => w.kind === 'question');
    const laterStoryIdx = shots.findIndex(
      (later, j) =>
        j > i &&
        later.component === 'StoryShot' &&
        shotPrimaryIllusPath(scene, later) === illusPath,
    );
    const hasInterveningNonIllus =
      laterStoryIdx > i + 1 &&
      shots
        .slice(i + 1, laterStoryIdx)
        .some((mid) => mid.component !== 'StoryShot' && mid.component !== 'TakeawayCard');
    const deferQuestionHookToStory =
      isQuestionTakeaway &&
      laterStoryIdx > i &&
      ((questionHookCountByPath.get(illusPath) ?? 0) >= 2 || hasInterveningNonIllus);

    if (deferQuestionHookToStory) {
      suppressed.set(s.id, illusPath);
      continue;
    }

    if (committedNonQuestionPaths.has(illusPath)) {
      suppressed.set(s.id, illusPath);
      continue;
    }

    if (!isQuestionTakeaway) {
      committedNonQuestionPaths.add(illusPath);
    }
  }

  return suppressed;
};

export type ScaleChainPresentation =
  | {readonly mode: 'key_point_card'}
  | {readonly mode: 'anatomy'; readonly diagramId: R5MechanismDiagramId | null};

/**
 * Selects the mechanism SVG (or KeyPointCard when repeating an unsuitable diagram without scale_bar)
 * strictly from doctor-approved scene/shot metadata.
 */
export const selectScaleChainPresentation = (
  scene: Scene,
  shot: {readonly tier: string | null; readonly text_windows: ReadonlyArray<{readonly kind: string}>},
): ScaleChainPresentation => {
  const subject = scene.anatomy?.subject;
  const hasScaleBar = shot.text_windows.some((w) => w.kind === 'scale_bar');
  const combinedText = normalizeSceneText(`${scene.on_screen_text ?? ''} ${scene.narration}`);

  if (
    !hasScaleBar &&
    (subject === 'muscle_tumor_amino_acid_balance' || subject === 'muscle_protein_turnover') &&
    /(chưa chặn được mất cân|đánh giá thêm|chăm sóc suy mòn.*chuyển hóa.*triệu chứng|triệu chứng cản ăn)/i.test(
      combinedText,
    )
  ) {
    return {mode: 'key_point_card'};
  }

  if (
    shot.tier === 'energy_protein' ||
    /cả năng lượng lẫn đạm|thiếu năng lượng vận hành|tổng khẩu phần cả ngày/i.test(combinedText)
  ) {
    return {mode: 'anatomy', diagramId: 'energy_protein_meal_balance'};
  }

  if (
    shot.tier === 'deficit_risk' ||
    /khẩu phần kiêng.*(năng lượng|đạm|vi chất)/i.test(combinedText)
  ) {
    return {mode: 'anatomy', diagramId: 'restrictive_diet_gap'};
  }

  if (/xưởng sửa chữa|tháo dỡ bên trong|đừng hiểu thành khối u/i.test(combinedText)) {
    return {mode: 'anatomy', diagramId: 'cachexia_workshop_balance'};
  }

  if (
    subject === 'muscle_wasting_section' &&
    (shot.tier === 'pathology' || /cái cân|cân nặng.*khối cơ|mỡ đang che/i.test(combinedText))
  ) {
    return {mode: 'anatomy', diagramId: 'scale_vs_muscle_composition'};
  }

  return {mode: 'anatomy', diagramId: null};
};

const isShotRenderedAsKeyPointCard = (
  scene: Scene,
  shot: ResolvedR5Shot,
  intraSuppressed: ReadonlyMap<string, string>,
  crossSceneSuppressed?: ReadonlySet<string>,
): boolean => {
  if (shot.component === 'ReferenceDistribution') {
    return selectReferenceDistributionMode(scene, shot) === 'key_point_card';
  }
  if (shot.component === 'ScaleChain') {
    return selectScaleChainPresentation(scene, shot).mode === 'key_point_card';
  }
  if (shot.component === 'StoryShot' || shot.component === 'TakeawayCard') {
    if (intraSuppressed.has(shot.id)) return true;
    const illus = shotPrimaryIllusPath(scene, shot);
    return Boolean(
      illus &&
        (crossSceneSuppressed?.has(illus) || FALLBACK_KEYPOINT_ILLUSTRATION_PATHS.has(illus)),
    );
  }
  return false;
};

const buildProgressiveKeyPointForShot = (
  scene: Scene,
  shot: ResolvedR5Shot,
  allShots: readonly ResolvedR5Shot[],
  r5Contract: R5Contract | null | undefined,
  intraSuppressed: ReadonlyMap<string, string>,
  crossSceneSuppressed?: ReadonlySet<string>,
): {kicker: string; items: KeyPointItem[]; activeIndexOverride: number | null} => {
  const previousTexts: string[] = [];
  let keyPointSequenceIndex = 0;

  const hasLaterNonDistKeyPoint = allShots.some(
    (s) =>
      s.component !== 'ReferenceDistribution' &&
      isShotRenderedAsKeyPointCard(scene, s, intraSuppressed, crossSceneSuppressed),
  );
  const shouldPreferTimed = (candidate: ResolvedR5Shot, seqIdx: number): boolean =>
    candidate.component === 'ReferenceDistribution' && (seqIdx > 0 || hasLaterNonDistKeyPoint);

  for (const candidate of allShots) {
    if (candidate.id === shot.id) break;
    if (!isShotRenderedAsKeyPointCard(scene, candidate, intraSuppressed, crossSceneSuppressed)) {
      continue;
    }
    const prevModel = buildKeyPointCardModel(scene, candidate, r5Contract, {
      shotSequenceIndex: keyPointSequenceIndex,
      previousShotTexts: previousTexts,
      preferTimedNarration: shouldPreferTimed(candidate, keyPointSequenceIndex),
    });
    for (const item of prevModel.items) {
      previousTexts.push(item.text);
    }
    keyPointSequenceIndex += 1;
  }

  const model = buildKeyPointCardModel(scene, shot, r5Contract, {
    shotSequenceIndex: keyPointSequenceIndex,
    previousShotTexts: previousTexts,
    preferTimedNarration: shouldPreferTimed(shot, keyPointSequenceIndex),
  });

  // If consecutive KeyPointCard shots still landed on identical text (e.g. short shot overlapping same sentence),
  // split approved clauses or shift active row highlight so no two adjacent shots display an identical frozen card.
  if (keyPointSequenceIndex > 0 && model.items.length === 1 && previousTexts.includes(model.items[0].text)) {
    const clauses = normalizeSceneText(scene.narration)
      .split(/(?<=[.!?])\s+|\s*;\s*/)
      .map((s) => s.trim())
      .filter((s) => isCompleteKeyPoint(s) && !previousTexts.includes(s));
    if (clauses.length > 0) {
      const nextText = clauses[0];
      return {
        kicker: model.kicker,
        items: [
          {
            ...model.items[0],
            id: `${shot.id}-kp-0`,
            text: nextText,
          },
        ],
        activeIndexOverride: 0,
      };
    }
  }

  return {
    kicker: model.kicker,
    items: model.items,
    activeIndexOverride: null,
  };
};

/**
 * Scans scenes in chronological order and records every non-anatomy illustration path
 * (`assets/illustrations/*`) that has already appeared in an earlier scene.
 * First appearances stay intact; 2nd+ scene appearances render a PYH-003-style KeyPointCard instead.
 * Never suppresses anatomical assets (`assets/r5/*`) or brand/mascot assets (`assets/brand/*`).
 */
export const computeRepeatedIllustrationMap = (
  scenes: readonly Scene[],
): Map<string, Set<string>> => {
  const seen = new Set<string>();
  const suppressedByScene = new Map<string, Set<string>>();

  for (const scene of scenes) {
    const sceneIllus: string[] = [];
    for (const shot of scene.resolved_shots ?? []) {
      for (const path of shot.asset_paths ?? []) {
        if (path.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX) && !sceneIllus.includes(path)) {
          sceneIllus.push(path);
        }
      }
    }
    for (const asset of scene.visual_assets ?? []) {
      const path = asset.path;
      if (path.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX) && !sceneIllus.includes(path)) {
        sceneIllus.push(path);
      }
    }

    const repeats = new Set<string>();
    for (const path of sceneIllus) {
      if (seen.has(path)) {
        repeats.add(path);
      }
    }
    if (repeats.size > 0) {
      suppressedByScene.set(scene.id, repeats);
    }
    for (const path of sceneIllus) {
      seen.add(path);
    }
  }

  return suppressedByScene;
};

export type R5ShotRenderer = (ctx: R5ShotRenderContext) => React.ReactElement;

const failShot = (
  sceneId: string, shotId: string | null, reason: string, code = 'component.R5ShotScene',
): never => {
  const location = shotId === null ? sceneId : `${sceneId}/${shotId}`;
  const packet = JSON.stringify({code, scene: sceneId, shot: shotId, message: reason});
  throw new Error(`R5ShotScene (${location}): ${reason}\nPYH_INCIDENT ${packet}`);
};

const assertShotValid = (
  scene: Scene,
  shot: ResolvedR5Shot,
  allShots: readonly ResolvedR5Shot[],
  assets: readonly R5RevisionAsset[],
  stageActions?: R5LeakStageActions,
): void => {
  const issues = checkShot(shot, {
    sceneId: scene.id,
    allShots,
    r5Assets: assets,
    sceneVisualAssets: scene.visual_assets,
    textWindows: shot.text_windows,
    stageActions,
  });
  if (issues.length > 0) {
    failShot(scene.id, shot.id, issues[0].message, issues[0].code);
  }
};

const resolveShotAssets = (
  scene: Scene,
  shot: ResolvedR5Shot,
  provided?: readonly R5RevisionAsset[],
): R5RevisionAsset[] => {
  const {assets, issues} = resolveAndCheckShotAssets(scene.id, shot, provided, scene.visual_assets);
  if (issues.length > 0) {
    return failShot(scene.id, shot.id, issues[0].message, issues[0].code);
  }
  return assets;
};

const extractTiers = (
  shot: ResolvedR5Shot,
  allShots: readonly ResolvedR5Shot[],
): ScaleTier[] => extractShotTiers(shot, allShots);

const resolveSceneStageVisual = (
  scene: Scene,
  shot: ResolvedR5Shot,
): (TakeawayStageVisual & StoryShotSceneVisual) | null => {
  const path = resolveStageVisualPath(shot, scene.visual_assets);
  return path ? {assetPath: path} : null;
};

const resolveMascotForShot = (scene: Scene): TakeawayMascotConfig | null => {
  const mascotAsset = (scene.visual_assets ?? []).find(
    (a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path),
  );
  if (!mascotAsset) return null;
  return {
    assetPath: mascotAsset.path,
    pose: mascotAsset.pose ?? 'explain',
    side: 'right',
  };
};

const parseLabRows = (shot: ResolvedR5Shot): VnLabRow[] => {
  const windows = shot.text_windows.filter((w) => w.kind === 'lab_sheet' || w.kind === 'table');
  return windows.map((win, idx) => {
    const parts = win.text.split('|').map((part) => part.trim());
    const analyte = parts[0] || '';
    const rawFlag = parts[4];
    const flag: 'H' | 'L' | null = rawFlag === 'H' || rawFlag === 'L' ? rawFlag : null;
    return {
      id: `${shot.id}-row-${idx}`,
      analyte,
      result: parts[1] ? parts[1] : null,
      unit: parts[2] ? parts[2] : null,
      referenceRange: parts[3] ? parts[3] : null,
      flag,
      highlight: flag === 'H',
      claimIds: win.claim_ids,
    };
  });
};

const DEFAULT_ILLUSTRATIVE_CURVE: readonly DistributionPoint[] = [
  {x: 0.0, y: 0.04},
  {x: 0.2, y: 0.55},
  {x: 0.42, y: 0.94},
  {x: 0.65, y: 0.52},
  {x: 0.85, y: 0.16},
  {x: 1.0, y: 0.04},
];

const normalizeTierMatchText = (text: string): string =>
  text.replace(/\s+/g, ' ').trim().toLocaleLowerCase('vi-VN');

const matchTierIdForLabelWindow = (
  shot: ResolvedR5Shot,
  tiers: readonly ScaleTier[],
  frame: number,
): string | null => {
  const labelWindows = shot.text_windows.filter((w) => w.kind === 'label');
  if (labelWindows.length === 0 || tiers.length === 0) return null;

  const sameWindowGroups = new Map<string, number[]>();
  labelWindows.forEach((w, idx) => {
    const key = `${w.start_frame}:${w.end_frame}`;
    const group = sameWindowGroups.get(key) ?? [];
    group.push(idx);
    sameWindowGroups.set(key, group);
  });

  const timedLabels = labelWindows.map((w, idx) => {
    const key = `${w.start_frame}:${w.end_frame}`;
    const group = sameWindowGroups.get(key)!;
    let revealStart = w.start_frame;
    if (group.length >= 2) {
      const posInGroup = group.indexOf(idx);
      const groupDur = Math.max(1, w.end_frame - w.start_frame);
      const stepFrames = Math.min(105, Math.max(1, Math.floor(groupDur / group.length)));
      revealStart = w.start_frame + posInGroup * stepFrames;
    }
    return {text: w.text, startFrame: revealStart, endFrame: w.end_frame};
  });

  const activeLabels = timedLabels.filter((w) => frame >= w.startFrame && frame < w.endFrame);
  const candidates =
    activeLabels.length > 0
      ? [...activeLabels].reverse()
      : [...timedLabels.filter((w) => frame >= w.startFrame)].reverse();

  for (const candidate of candidates) {
    const normLabel = normalizeTierMatchText(candidate.text);
    if (!normLabel) continue;
    const matched = tiers.find(
      (t) => normalizeTierMatchText(t.label) === normLabel || normalizeTierMatchText(t.id) === normLabel,
    );
    if (matched) return matched.id;
  }
  return null;
};

const resolveScaleChainActiveTierId = (
  shot: ResolvedR5Shot,
  tiers: readonly ScaleTier[],
  frame: number,
): string => {
  const hasExplicitScaleBar = shot.text_windows.some((w) => w.kind === 'scale_bar');
  const tierInList = Boolean(shot.tier && tiers.some((t) => t.id === shot.tier));
  if (hasExplicitScaleBar && !tierInList) {
    const matchedByLabel = matchTierIdForLabelWindow(shot, tiers, frame);
    if (matchedByLabel) {
      return matchedByLabel;
    }
    if (shot.actions.length > 1) {
      let activeActionIdx = shot.actions.findIndex(
        (a) => frame >= a.start_frame && frame < a.end_frame,
      );
      if (activeActionIdx < 0) {
        if (frame < shot.actions[0].start_frame) {
          activeActionIdx = 0;
        } else {
          let lastStarted = 0;
          for (let i = 0; i < shot.actions.length; i++) {
            if (frame >= shot.actions[i].start_frame) {
              lastStarted = i;
            }
          }
          activeActionIdx = lastStarted;
        }
      }
      const clampedIdx = Math.max(0, Math.min(tiers.length - 1, activeActionIdx));
      return tiers[clampedIdx].id;
    }
    const duration = Math.max(1, shot.end_frame - shot.start_frame);
    const localFrame = Math.max(0, frame - shot.start_frame);
    const idx = Math.max(
      0,
      Math.min(tiers.length - 1, Math.floor((localFrame / duration) * tiers.length)),
    );
    return tiers[idx].id;
  }
  return shot.tier ?? tiers[0]?.id ?? '';
};

const renderScaleChain: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  r5Contract,
  frame,
  suppressedIllustrationPaths,
  intraSceneSuppressedByShot,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  const presentation = selectScaleChainPresentation(scene, shot);
  if (presentation.mode === 'key_point_card') {
    const intraMap =
      intraSceneSuppressedByShot ??
      computeIntraSceneSuppressedMap(scene, allShots, suppressedIllustrationPaths);
    const model = buildProgressiveKeyPointForShot(
      scene,
      shot,
      allShots,
      r5Contract,
      intraMap,
      suppressedIllustrationPaths,
    );
    const mascot = resolveMascotForShot(scene);
    return (
      <KeyPointCard
        shot={shot}
        layout={layout}
        kicker={model.kicker}
        items={model.items}
        mascot={mascot ? {assetPath: mascot.assetPath, pose: mascot.pose} : null}
        activeIndexOverride={model.activeIndexOverride}
        frame={frame}
      />
    );
  }
  const tiers = extractTiers(shot, allShots);
  return (
    <ScaleChain
      shot={shot}
      layout={layout}
      assets={assets}
      tiers={tiers}
      activeTierId={resolveScaleChainActiveTierId(shot, tiers, frame)}
      anatomy={scene.anatomy ?? null}
      diagramId={presentation.diagramId}
      beats={scene.beats ?? null}
      frame={frame}
    />
  );
};

const ASSET_ANCHOR_PROFILES: ReadonlyArray<{
  match: RegExp;
  bodyOrientation: ZoomBodyOrientation;
  fromAnchor: {x: number; y: number};
  toAnchor: {x: number; y: number; radius: number};
  landmarkPoints: ReadonlyArray<{x: number; y: number}>;
}> = [
  {
    match: /reactome-muscle/i,
    bodyOrientation: 'none',
    fromAnchor: {x: 0.40, y: 0.58},
    toAnchor: {x: 0.54, y: 0.46, radius: 52},
    landmarkPoints: [
      {x: 0.54, y: 0.46},
      {x: 0.54, y: 0.46},
      {x: 0.64, y: 0.38},
    ],
  },
  {
    match: /servier-liver-gallbladder/i,
    bodyOrientation: 'patient_right_on_screen_left',
    fromAnchor: {x: 0.34, y: 0.36},
    toAnchor: {x: 0.38, y: 0.40, radius: 52},
    landmarkPoints: [
      {x: 0.38, y: 0.40},
      {x: 0.52, y: 0.36},
      {x: 0.44, y: 0.44},
    ],
  },
  {
    match: /servier-kidney-section/i,
    bodyOrientation: 'none',
    fromAnchor: {x: 0.46, y: 0.44},
    toAnchor: {x: 0.43, y: 0.48, radius: 48},
    landmarkPoints: [
      {x: 0.43, y: 0.48},
      {x: 0.47, y: 0.52},
      {x: 0.45, y: 0.62},
    ],
  },
];

const renderZoomChain: R5ShotRenderer = ({
  scene,
  shot,
  previousShot,
  nextShot,
  allShots,
  layout,
  assets,
  providedAssets,
  frame,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  const tier = shot.tier!;
  const primaryAssetPath = shot.asset_paths[0] ?? '';
  const profile = ASSET_ANCHOR_PROFILES.find((p) => p.match.test(primaryAssetPath)) ?? null;

  // Detect paired Liver + Kidney scenes (e.g. S36 comparing Gan and Thận) so neither organ is mislabeled.
  const liverShot = allShots.find(
    (s) => s.component === 'ZoomChain' && s.asset_paths.some((p) => /servier-liver-gallbladder/i.test(p)),
  );
  const kidneyShot = allShots.find(
    (s) => s.component === 'ZoomChain' && s.asset_paths.some((p) => /servier-kidney-section/i.test(p)),
  );
  const combinedPool = [...assets, ...(providedAssets ?? [])];
  const liverAsset = liverShot
    ? combinedPool.find((a) => a.path === liverShot.asset_paths[0])
    : null;
  const kidneyAsset = kidneyShot
    ? combinedPool.find((a) => a.path === kidneyShot.asset_paths[0])
    : null;
  const isPairedLiverKidney = Boolean(
    liverAsset &&
      kidneyAsset &&
      (/gan\s+thận|cân\s+nặng.*chức\s+năng\s+cơ\s+quan/i.test(
        `${scene.on_screen_text ?? ''} ${scene.narration}`,
      ) ||
        shot.text_windows.some((w) => w.text === 'Cân nặng' || w.text === 'Gan thận')),
  );

  const pairedPanels: ZoomPairedPanel[] | null =
    isPairedLiverKidney && liverAsset && kidneyAsset
      ? [
          {
            id: 'liver',
            label: 'Gan',
            assetPath: liverAsset.path,
            active: /servier-liver-gallbladder/i.test(primaryAssetPath),
          },
          {
            id: 'kidney',
            label: 'Thận',
            assetPath: kidneyAsset.path,
            active: /servier-kidney-section/i.test(primaryAssetPath),
          },
        ]
      : null;

  const sanitizeOrganLabel = (raw: string): string => {
    if (/servier-liver-gallbladder/i.test(primaryAssetPath) && raw === 'Cân nặng') {
      return 'Gan';
    }
    if (/servier-kidney-section/i.test(primaryAssetPath) && raw === 'Gan thận') {
      return 'Thận';
    }
    return raw;
  };

  const labelWindows = shot.text_windows.filter((w) => w.kind === 'label');
  const singleLandmarkCentered = labelWindows.length === 1 && Boolean(profile);
  const landmarks: ZoomLandmark[] =
    labelWindows.length > 0
      ? labelWindows.map((w, idx) => {
          const pt = singleLandmarkCentered && profile
            ? {x: profile.toAnchor.x, y: profile.toAnchor.y}
            : profile
              ? profile.landmarkPoints[idx % profile.landmarkPoints.length]
              : {x: Math.min(0.78, 0.28 + idx * 0.24), y: Math.min(0.78, 0.34 + idx * 0.22)};
          return {
            id: `${shot.id}-lm-${idx}`,
            label: sanitizeOrganLabel(w.text),
            x: pt.x,
            y: pt.y,
            claimIds: w.claim_ids,
            startFrame: w.start_frame,
            endFrame: w.end_frame,
          };
        })
      : shot.actions.map((action, idx) => {
          const pt = profile
            ? profile.landmarkPoints[idx % profile.landmarkPoints.length]
            : {x: Math.min(0.78, 0.3 + idx * 0.22), y: Math.min(0.78, 0.36 + idx * 0.2)};
          return {
            id: `${shot.id}-action-lm-${idx}`,
            label: sanitizeOrganLabel(action.compartment),
            x: pt.x,
            y: pt.y,
            claimIds: [],
            startFrame: action.start_frame,
            endFrame: action.end_frame,
          };
        });

  const fromTierId = previousShot?.tier ?? tier;
  const toTierId = nextShot?.tier ?? tier;
  const fromAnchor: ZoomAnchor = {
    tierId: fromTierId,
    x: profile ? profile.fromAnchor.x : 0.38,
    y: profile ? profile.fromAnchor.y : 0.46,
  };
  const toAnchor: ZoomAnchor = {
    tierId: toTierId,
    x: profile ? profile.toAnchor.x : 0.62,
    y: profile ? profile.toAnchor.y : 0.54,
    radius: profile ? profile.toAnchor.radius : 48,
  };

  const baseTiers = extractTiers(shot, allShots);
  const hasExplicitScaleBar = shot.text_windows.some((w) => w.kind === 'scale_bar');
  const tiers: ScaleTier[] = [...baseTiers];
  if (!hasExplicitScaleBar) {
    const tierIds = new Set(baseTiers.map((t) => t.id));
    for (const required of [fromTierId, toTierId]) {
      const approvedLabel = resolveApprovedTierLabel(required);
      if (approvedLabel && !tierIds.has(required)) {
        tierIds.add(required);
        tiers.push({id: required, label: approvedLabel});
      }
    }
  }

  const effectiveAssets =
    pairedPanels && providedAssets?.length ? [...assets, ...providedAssets.filter((pa) => !assets.some((a) => a.path === pa.path))] : assets;

  return (
    <ZoomChain
      shot={shot}
      layout={layout}
      assets={effectiveAssets}
      fromAnchor={fromAnchor}
      toAnchor={toAnchor}
      landmarks={landmarks}
      tiers={tiers}
      bodyOrientation={pairedPanels ? 'none' : (profile?.bodyOrientation ?? 'patient_right_on_screen_left')}
      pairedPanels={pairedPanels}
      pairedCaption={pairedPanels ? (scene.on_screen_text ?? null) : null}
      frame={frame}
    />
  );
};

const renderTakeawayCard: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  r5Contract,
  frame,
  suppressedIllustrationPaths,
  intraSceneSuppressedByShot,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  const candidates = shot.text_windows.filter(
    (w) => w.kind === 'takeaway' || w.kind === 'question',
  );
  const active =
    candidates.find((w) => frame >= w.start_frame && frame < w.end_frame) ?? candidates[0];
  const mascot = resolveMascotForShot(scene);
  const illustration = assets.find((asset) => asset.path.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX));
  const stageVisual = resolveSceneStageVisual(scene, shot)
    ?? (illustration ? {assetPath: illustration.path} : null);
  const intraMap =
    intraSceneSuppressedByShot ??
    computeIntraSceneSuppressedMap(scene, allShots, suppressedIllustrationPaths);
  const suppressedPath =
    intraMap.get(shot.id) ??
    (stageVisual && suppressedIllustrationPaths?.has(stageVisual.assetPath) ? stageVisual.assetPath : null);

  if (suppressedPath) {
    const model = buildProgressiveKeyPointForShot(
      scene,
      shot,
      allShots,
      r5Contract,
      intraMap,
      suppressedIllustrationPaths,
    );
    return (
      <KeyPointCard
        shot={shot}
        layout={layout}
        kicker={model.kicker}
        items={model.items}
        mascot={mascot ? {assetPath: mascot.assetPath, pose: mascot.pose} : null}
        suppressedAssetPath={suppressedPath}
        activeIndexOverride={model.activeIndexOverride}
        frame={frame}
      />
    );
  }

  return (
    <TakeawayCard
      shot={shot}
      layout={layout}
      assets={assets}
      text={active.text}
      claimIds={active.claim_ids}
      tag={active.kind === 'question' ? 'Câu hỏi' : 'Chốt'}
      mascot={mascot}
      stageVisual={stageVisual}
      frame={frame}
    />
  );
};

const renderVnLabSheet: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  assertShotValid(scene, shot, allShots, assets);
  const rows = parseLabRows(shot);
  return (
    <VnLabSheet
      shot={shot}
      layout={layout}
      assets={assets}
      title={scene.on_screen_text ?? 'Kết quả xét nghiệm'}
      rows={rows}
      frame={frame}
    />
  );
};

const renderReferenceDistribution: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  r5Contract,
  frame,
  suppressedIllustrationPaths,
  intraSceneSuppressedByShot,
}) => {
  // action.outcome is a machine id (lam_ro_y_chinh_1); never put it on screen.
  assertShotValid(scene, shot, allShots, assets);
  const mode = selectReferenceDistributionMode(scene, shot);

  if (mode === 'key_point_card') {
    const intraMap =
      intraSceneSuppressedByShot ??
      computeIntraSceneSuppressedMap(scene, allShots, suppressedIllustrationPaths);
    const model = buildProgressiveKeyPointForShot(
      scene,
      shot,
      allShots,
      r5Contract,
      intraMap,
      suppressedIllustrationPaths,
    );
    const mascot = resolveMascotForShot(scene);
    return (
      <KeyPointCard
        shot={shot}
        layout={layout}
        kicker={model.kicker}
        items={model.items}
        mascot={mascot ? {assetPath: mascot.assetPath, pose: mascot.pose} : null}
        activeIndexOverride={model.activeIndexOverride}
        frame={frame}
      />
    );
  }

  const forestSpec = mode === 'forest_plot' ? parseForestPlotSpec(scene, shot) : null;
  const vennSpec = mode === 'venn_overlap' ? parseVennOverlapSpec(scene, shot) : null;
  const shotLabels = shot.text_windows.map((w) => w.text);
  const shotNote =
    mode === 'forest_plot' || mode === 'venn_overlap'
      ? extractShotAlignedSentence(scene, shot)
      : null;

  const bandSources = shot.text_windows.map((w) => ({label: w.text, claimIds: w.claim_ids}));

  const tones: readonly DistributionBand['tone'][] = ['teal', 'yellow', 'navy'];
  const span = 1 / bandSources.length;
  const bands: DistributionBand[] = bandSources.map((item, idx) => ({
    id: `${shot.id}-band-${idx}`,
    label: item.label,
    startX: Number((idx * span).toFixed(3)),
    endX: Number(((idx + 1) * span).toFixed(3)),
    tone: tones[idx % tones.length],
    claimIds: item.claimIds,
  }));

  const markers: DistributionMarker[] = shot.text_windows
    .filter((w) => w.kind === 'label')
    .map((w, idx, arr) => ({
      id: `${shot.id}-marker-${idx}`,
      label: w.text,
      x: (idx + 1) / (arr.length + 1),
      tone: 'alert' as const,
      claimIds: w.claim_ids,
    }));

  return (
    <ReferenceDistribution
      shot={shot}
      layout={layout}
      assets={assets}
      title={scene.on_screen_text ?? 'Phân bố tham chiếu'}
      points={DEFAULT_ILLUSTRATIVE_CURVE}
      bands={bands}
      markers={markers}
      mode={forestSpec ? 'forest_plot' : vennSpec ? 'venn_overlap' : 'distribution'}
      forestSpec={forestSpec}
      vennSpec={vennSpec}
      shotLabels={shotLabels}
      shotNote={shotNote}
      frame={frame}
    />
  );
};

const renderCreditCard: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  creditAssets: providedCreditAssets,
  frame,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  const mergedCredits: R5RevisionAsset[] = [];
  const seen = new Set<string>();
  for (const asset of [...assets, ...(providedCreditAssets ?? [])]) {
    if (!seen.has(asset.path)) {
      seen.add(asset.path);
      mergedCredits.push(asset);
    }
  }
  let effectiveShot = shot;
  if (scene.visual === 'brand_outro') {
    const {brandStartFrame} = computeR5BrandOutroWindow(scene.duration_frames, allShots);
    if (brandStartFrame > shot.start_frame && shot.end_frame > brandStartFrame) {
      effectiveShot = {...shot, end_frame: brandStartFrame};
    }
  }

  return (
    <CreditCard
      shot={effectiveShot}
      layout={layout}
      assets={mergedCredits}
      frame={frame}
    />
  );
};

const renderLiverLeakSignature: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  stageActions,
  frame,
}) => {
  assertShotValid(scene, shot, allShots, assets, stageActions);
  return (
    <R5LiverLeakSignature
      shot={shot}
      layout={layout}
      assets={assets}
      stageActions={stageActions}
      frame={frame}
    />
  );
};

const renderStoryShot: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  r5Contract,
  frame,
  suppressedIllustrationPaths,
  intraSceneSuppressedByShot,
}) => {
  const sceneVisual = resolveSceneStageVisual(scene, shot);
  assertShotValid(scene, shot, allShots, assets);
  const mascotAsset = (scene.visual_assets ?? []).find(
    (a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path),
  );
  const mascot: StoryShotMascot | null = mascotAsset
    ? {assetPath: mascotAsset.path, pose: mascotAsset.pose ?? 'explain'}
    : null;
  const intraMap =
    intraSceneSuppressedByShot ??
    computeIntraSceneSuppressedMap(scene, allShots, suppressedIllustrationPaths);
  const suppressedPath =
    intraMap.get(shot.id) ??
    (sceneVisual && suppressedIllustrationPaths?.has(sceneVisual.assetPath)
      ? sceneVisual.assetPath
      : null) ??
    shot.asset_paths.find((p) => suppressedIllustrationPaths?.has(p)) ??
    null;

  if (suppressedPath) {
    const model = buildProgressiveKeyPointForShot(
      scene,
      shot,
      allShots,
      r5Contract,
      intraMap,
      suppressedIllustrationPaths,
    );
    return (
      <KeyPointCard
        shot={shot}
        layout={layout}
        kicker={model.kicker}
        items={model.items}
        mascot={mascot}
        suppressedAssetPath={suppressedPath}
        activeIndexOverride={model.activeIndexOverride}
        frame={frame}
      />
    );
  }

  const brandVisual = (scene.visual_assets ?? []).find(
    (a) => a.role === 'brand' && isValidRelativeAssetPath(a.path),
  );
  const brandAsset: StoryShotBrandAsset | null = brandVisual
    ? {assetPath: brandVisual.path}
    : null;
  return (
    <StoryShot
      shot={shot}
      layout={layout}
      assets={assets}
      sceneVisual={sceneVisual}
      mascot={mascot}
      brandAsset={brandAsset}
      frame={frame}
    />
  );
};

const renderMythOpener: R5ShotRenderer = ({
  scene,
  shot,
  allShots,
  layout,
  assets,
  frame,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  return <MythOpener shot={shot} layout={layout} frame={frame} />;
};

/** Fixed registry of allowed R5 shot components. Unknown component IDs always fail closed. */
export const R5_COMPONENT_REGISTRY: Readonly<Record<R5ComponentId, R5ShotRenderer>> = Object.freeze({
  ScaleChain: renderScaleChain,
  ZoomChain: renderZoomChain,
  TakeawayCard: renderTakeawayCard,
  VnLabSheet: renderVnLabSheet,
  ReferenceDistribution: renderReferenceDistribution,
  CreditCard: renderCreditCard,
  R5LiverLeakSignature: renderLiverLeakSignature,
  StoryShot: renderStoryShot,
  MythOpener: renderMythOpener,
});

export type ActiveR5ShotResolution = {
  shots: readonly ResolvedR5Shot[];
  activeShot: ResolvedR5Shot;
  activeIndex: number;
  previousShot: ResolvedR5Shot | null;
  nextShot: ResolvedR5Shot | null;
  anchorTransition: string;
};

type RawResolvedShot = NonNullable<Scene['resolved_shots']>[number];

const normalizeResolvedShot = (raw: RawResolvedShot): ResolvedR5Shot => ({
  ...raw,
  long_shot_reason: raw.long_shot_reason ?? null,
  text_windows: raw.text_windows.map((w) => ({
    ...w,
    claim_ids: w.claim_ids ?? [],
    exception_reason: w.exception_reason ?? null,
  })),
});

const clampIntervalToShot = <T extends {start_frame: number; end_frame: number}>(
  item: T,
  shotStart: number,
  shotEnd: number,
): T => {
  const origDur = Math.max(1, item.end_frame - item.start_frame);
  const start = Math.max(shotStart, Math.min(shotEnd - 1, item.start_frame));
  const end = Math.max(start + 1, Math.min(shotEnd, Math.max(item.end_frame, start + Math.min(origDur, shotEnd - start))));
  return {...item, start_frame: start, end_frame: end};
};

/**
 * Ensures every CreditCard shot receives enough readable time (based on its word count)
 * by borrowing frames from adjacent non-CreditCard shots in the SAME scene without ever
 * extending the scene duration or narration. On `brand_outro` scenes, guarantees the
 * CreditCard finishes its reading window cleanly BEFORE `R5BrandOutroCard` takes over.
 * Mirrored in Python `src/healthvideo/render/quality.py::_rebalance_credit_card_shots`.
 */
export const rebalanceCreditCardShots = (
  shots: readonly ResolvedR5Shot[],
  durationFrames: number,
  isBrandOutro: boolean,
): ResolvedR5Shot[] => {
  if (shots.length < 2) {
    return [...shots];
  }
  const creditIndices: number[] = [];
  for (let i = 0; i < shots.length; i += 1) {
    if (shots[i].component === 'CreditCard') {
      creditIndices.push(i);
    }
  }
  if (creditIndices.length === 0) {
    return [...shots];
  }

  const brandStartFrame = isBrandOutro
    ? computeR5BrandOutroWindow(durationFrames, shots).brandStartFrame
    : durationFrames;
  const durations = shots.map((s) => Math.max(1, s.end_frame - s.start_frame));
  const minPreserved = shots.map((s) =>
    Math.min(Math.max(1, s.end_frame - s.start_frame), CREDIT_MIN_ADJACENT_SHOT_FRAMES),
  );

  for (const ci of creditIndices) {
    const startBefore = durations.slice(0, ci).reduce((acc, d) => acc + d, 0);
    const endBefore = startBefore + durations[ci];
    const visibleEnd = isBrandOutro ? Math.min(endBefore, brandStartFrame) : endBefore;
    const minNeeded = computeCreditMinDurationFrames(shots[ci]);
    const currentVisible = Math.max(0, visibleEnd - startBefore);
    let deficit = Math.max(0, minNeeded - currentVisible);
    if (deficit === 0) continue;

    // 1) Borrow from preceding non-CreditCard shots (nearest first) so CreditCard starts earlier.
    for (let j = ci - 1; j >= 0 && deficit > 0; j -= 1) {
      if (shots[j].component === 'CreditCard') continue;
      const spare = Math.max(0, durations[j] - minPreserved[j]);
      if (spare === 0) continue;
      const take = Math.min(spare, deficit);
      durations[j] -= take;
      durations[ci] += take;
      deficit -= take;
    }

    // 2) If still short and not capped by brandStartFrame at endBefore, borrow from following shots.
    if (deficit > 0 && (!isBrandOutro || endBefore < brandStartFrame)) {
      const capAfter = isBrandOutro ? Math.max(0, brandStartFrame - endBefore) : deficit;
      let borrowAfter = Math.min(deficit, capAfter);
      for (let j = ci + 1; j < shots.length && borrowAfter > 0; j += 1) {
        if (shots[j].component === 'CreditCard') continue;
        const spare = Math.max(0, durations[j] - minPreserved[j]);
        if (spare === 0) continue;
        const take = Math.min(spare, borrowAfter);
        durations[j] -= take;
        durations[ci] += take;
        borrowAfter -= take;
      }
    }
  }

  let cursor = 0;
  return shots.map((shot, idx) => {
    const newStart = cursor;
    const newEnd = idx === shots.length - 1 ? durationFrames : cursor + durations[idx];
    cursor = newEnd;
    if (newStart === shot.start_frame && newEnd === shot.end_frame) {
      return shot;
    }
    const isCredit = shot.component === 'CreditCard';
    const creditVisibleEnd = isCredit && isBrandOutro
      ? Math.max(newStart + 1, Math.min(newEnd, brandStartFrame))
      : newEnd;
    return {
      ...shot,
      start_frame: newStart,
      end_frame: newEnd,
      actions: shot.actions.map((a) => clampIntervalToShot(a, newStart, newEnd)),
      text_windows: shot.text_windows.map((w) => {
        if (isCredit && w.kind === 'credit') {
          const maxEnd = Math.min(creditVisibleEnd, newStart + CREDIT_MAX_PAGE_FRAMES);
          return {...w, start_frame: newStart, end_frame: Math.max(newStart + 1, maxEnd)};
        }
        return clampIntervalToShot(w, newStart, newEnd);
      }),
    };
  });
};

/**
 * Validates all resolved shots on an R5 scene and selects the single primary shot for `frame`.
 * Fails closed with scene and shot IDs on missing data, unknown components, tabs, or invalid bounds.
 */
export const resolveActiveR5Shot = (
  scene: Scene,
  frame: number,
): ActiveR5ShotResolution => {
  assertNoR5TabLayout(scene, 'r5_v1');

  const rawShots = scene.resolved_shots;
  if (!rawShots || rawShots.length === 0) {
    return failShot(scene.id, null, 'missing resolved_shots', 'component.R5ShotScene.missing_shots');
  }
  const normalizedShots: ResolvedR5Shot[] = rawShots.map(normalizeResolvedShot);

  for (let i = 0; i < normalizedShots.length; i++) {
    const shot = normalizedShots[i];
    if (!Object.prototype.hasOwnProperty.call(R5_COMPONENT_REGISTRY, shot.component)) {
      failShot(scene.id, shot.id, `unknown R5 component "${String(shot.component)}"`);
    }
    if (shot.end_frame <= shot.start_frame || shot.start_frame < 0) {
      failShot(
        scene.id,
        shot.id,
        `invalid frame interval [${shot.start_frame}, ${shot.end_frame})`,
      );
    }
    if (i > 0 && shot.start_frame < normalizedShots[i - 1].end_frame) {
      failShot(
        scene.id,
        shot.id,
        `overlapping shot interval [${shot.start_frame}, ${shot.end_frame}) after ${normalizedShots[i - 1].id}`,
      );
    }
    for (const win of shot.text_windows) {
      if (win.text.includes('\t')) {
        failShot(scene.id, shot.id, 'R5 text_window forbids tab layout');
      }
    }
  }

  const shots = rebalanceCreditCardShots(
    normalizedShots,
    scene.duration_frames,
    scene.visual === 'brand_outro',
  );

  let activeIndex = shots.findIndex((s) => frame >= s.start_frame && frame < s.end_frame);
  if (activeIndex < 0) {
    if (frame < shots[0].start_frame) {
      failShot(scene.id, shots[0].id, `frame ${frame} falls before first shot start ${shots[0].start_frame}`);
    }
    const last = shots[shots.length - 1];
    if (frame >= last.end_frame && frame <= scene.duration_frames) {
      activeIndex = shots.length - 1;
    } else {
      failShot(scene.id, '*', `frame ${frame} falls in a gap between resolved shots`);
    }
  }

  const activeShot = shots[activeIndex];
  const previousShot = activeIndex > 0 ? shots[activeIndex - 1] : null;
  const nextShot = activeIndex < shots.length - 1 ? shots[activeIndex + 1] : null;
  const fromAnchor = previousShot?.tier ?? previousShot?.id ?? 'scene_start';
  const toAnchor = activeShot.tier ?? activeShot.id;
  const anchorTransition = `${fromAnchor}->${toAnchor}`;

  return {shots, activeShot, activeIndex, previousShot, nextShot, anchorTransition};
};

export const R5_SHOT_CROSSFADE_FRAMES = 6;
export const R5_BRAND_OUTRO_CHANNEL_NAME = 'Protect Your Health';
export const R5_BRAND_OUTRO_DISCLAIMER =
  'Nội dung mang tính giáo dục sức khỏe · Không thay thế tư vấn khám bệnh trực tiếp';
export const R5_BRAND_OUTRO_MIN_HOLD_FRAMES = 60; // 2.0s at 30fps
export const R5_BRAND_OUTRO_PREFERRED_HOLD_FRAMES = 90; // 3.0s at 30fps
export const R5_BRAND_OUTRO_FADE_FRAMES = 10;

export type R5BrandOutroWindow = {
  brandStartFrame: number;
  holdFrames: number;
  fadeFrames: number;
};

/**
 * Reserves the tail of every R5 `brand_outro` scene (at least 2 seconds and the final frame)
 * for the flat brand card showing the PYH logo and channel name after credits finish.
 * When a CreditCard shot precedes the brand tail, yields preferred hold down to the 2.0s
 * minimum if needed so CreditCard gets its full reading window without extending the scene.
 */
export const computeR5BrandOutroWindow = (
  durationFrames: number,
  shots?: readonly Pick<ResolvedR5Shot, 'component' | 'start_frame' | 'end_frame' | 'text_windows' | 'asset_paths'>[],
): R5BrandOutroWindow => {
  const safeDuration = Math.max(1, Math.floor(durationFrames));
  let holdFrames =
    safeDuration >= 150
      ? R5_BRAND_OUTRO_PREFERRED_HOLD_FRAMES
      : safeDuration >= 100
        ? R5_BRAND_OUTRO_MIN_HOLD_FRAMES + R5_BRAND_OUTRO_FADE_FRAMES
        : Math.min(safeDuration, R5_BRAND_OUTRO_MIN_HOLD_FRAMES);

  if (shots && shots.length > 0 && holdFrames > R5_BRAND_OUTRO_MIN_HOLD_FRAMES) {
    const creditIndex = shots.findIndex((s) => s.component === 'CreditCard');
    if (creditIndex >= 0) {
      const minPreFrames = shots
        .slice(0, creditIndex)
        .reduce((acc, s) => acc + Math.min(Math.max(1, s.end_frame - s.start_frame), CREDIT_MIN_ADJACENT_SHOT_FRAMES), 0);
      const minCreditFrames = computeCreditMinDurationFrames(shots[creditIndex]);
      const neededBeforeBrand = minPreFrames + minCreditFrames;
      if (safeDuration - holdFrames < neededBeforeBrand) {
        holdFrames = Math.max(R5_BRAND_OUTRO_MIN_HOLD_FRAMES, safeDuration - neededBeforeBrand);
      }
    }
  }

  const brandStartFrame = Math.max(0, safeDuration - holdFrames);
  const fadeFrames = brandStartFrame === 0 ? 0 : Math.min(R5_BRAND_OUTRO_FADE_FRAMES, holdFrames);
  return {brandStartFrame, holdFrames, fadeFrames};
};

export type R5BrandOutroGeometry = {
  readonly portrait: boolean;
  readonly contentBox: Box;
  readonly mascotBox: Box | null;
  readonly creditBox: Box | null;
};

/**
 * Computes disjoint, safe-zone boxes for R5BrandOutroCard so logo/CTA, mascot,
 * and optional CreditCard attribution line never collide on 16:9 or 9:16.
 */
export const computeR5BrandOutroGeometry = (
  layout: FrameLayout,
  hasMascot: boolean,
  hasCredit: boolean,
): R5BrandOutroGeometry => {
  const portrait = isPortraitLayout(layout);
  if (portrait) {
    const safe = shortsContentSafeBox(layout);
    const contentBottom = r5PortraitContentBottom(layout);
    const creditHeight = hasCredit ? 124 : 0;
    const creditGap = hasCredit ? 16 : 0;
    const creditBox: Box | null = hasCredit
      ? {
          left: safe.left,
          top: contentBottom - creditHeight - 12,
          width: safe.width,
          height: creditHeight,
        }
      : null;
    const top = 110;
    const bottomLimit = creditBox ? creditBox.top - creditGap : contentBottom - 32;
    return {
      portrait: true,
      contentBox: {
        left: safe.left,
        top,
        width: safe.width,
        height: Math.max(420, bottomLimit - top),
      },
      mascotBox: null,
      creditBox,
    };
  }

  const left = 112;
  const rightMargin = hasMascot ? 420 : 112;
  const colWidth = layout.frame.width - left - rightMargin;
  const mascotBox: Box | null = hasMascot
    ? {
        left: layout.frame.width - 96 - 300,
        top: layout.frame.height - 64 - 380,
        width: 300,
        height: 380,
      }
    : null;
  const creditHeight = hasCredit ? 124 : 0;
  const creditBox: Box | null = hasCredit
    ? {
        left,
        top: layout.frame.height - 60 - creditHeight,
        width: colWidth,
        height: creditHeight,
      }
    : null;
  const contentTop = 64;
  const contentBottom = creditBox ? creditBox.top - 24 : layout.frame.height - 72;
  return {
    portrait: false,
    contentBox: {
      left,
      top: contentTop,
      width: colWidth,
      height: Math.max(480, contentBottom - contentTop),
    },
    mascotBox,
    creditBox,
  };
};

const R5BrandOutroCard: React.FC<{
  layout: FrameLayout;
  brandAssetPath: string | null;
  mascotAssetPath: string | null;
  mascotPose?: string | null;
  creditText?: string | null;
  opacity: number;
}> = ({layout, brandAssetPath, mascotAssetPath, mascotPose, creditText = null, opacity}) => {
  const geom = computeR5BrandOutroGeometry(layout, Boolean(mascotAssetPath), Boolean(creditText));
  const {portrait} = geom;
  const contentOpacity = Number((0.92 + 0.08 * opacity).toFixed(4));

  return (
    <AbsoluteFill
      data-r5-brand-outro="true"
      data-layout={portrait ? '9:16' : '16:9'}
      style={{
        backgroundColor: R5_PALETTE.navy,
        color: R5_PALETTE.bg,
        fontFamily: FONT_FAMILY,
        opacity: 1,
        overflow: 'hidden',
      }}
    >
      <div
        data-r5-outro-content="true"
        style={{
          position: 'absolute',
          left: geom.contentBox.left,
          top: geom.contentBox.top,
          width: geom.contentBox.width,
          height: geom.contentBox.height,
          display: 'flex',
          flexDirection: 'column',
          alignItems: portrait ? 'center' : 'flex-start',
          justifyContent: 'center',
          gap: portrait ? (creditText ? 18 : 24) : 28,
          opacity: contentOpacity,
        }}
      >
        {brandAssetPath ? (
          <div
            data-r5-outro-logo="true"
            data-brand-asset-path={brandAssetPath}
            style={{
              width: portrait ? 380 : 420,
              height: portrait ? 140 : 156,
              padding: '14px 28px',
              borderRadius: 24,
              backgroundColor: R5_PALETTE.surface,
              border: `3px solid ${R5_PALETTE.teal}`,
              boxShadow: '0 12px 28px rgba(0, 0, 0, 0.22)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              boxSizing: 'border-box',
            }}
          >
            <Img
              aria-label="Protect Your Health logo"
              src={staticFile(brandAssetPath)}
              style={{width: '100%', height: '100%', objectFit: 'contain'}}
            />
          </div>
        ) : null}

        <div
          data-r5-outro-channel-name="true"
          style={{
            fontSize: portrait ? 48 : 64,
            fontWeight: 800,
            color: R5_PALETTE.yellow,
            letterSpacing: '-0.01em',
            lineHeight: 1.15,
            textAlign: portrait ? 'center' : 'left',
          }}
        >
          {R5_BRAND_OUTRO_CHANNEL_NAME}
        </div>

        <div
          data-r5-outro-disclaimer="true"
          style={{
            fontSize: portrait ? 30 : 42,
            fontWeight: 700,
            color: R5_PALETTE.bg,
            lineHeight: 1.32,
            textAlign: portrait ? 'center' : 'left',
            maxWidth: portrait ? 920 : 1120,
          }}
        >
          {R5_BRAND_OUTRO_DISCLAIMER}
        </div>

        <div
          data-r5-outro-cta-row="true"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            justifyContent: portrait ? 'center' : 'flex-start',
            gap: portrait ? 16 : 24,
            marginTop: 4,
          }}
        >
          <div
            data-r5-outro-cta="subscribe"
            style={{
              padding: portrait ? '14px 32px' : '18px 40px',
              borderRadius: 999,
              backgroundColor: R5_PALETTE.tealDark,
              border: '2.5px solid #6EE7E7',
              color: '#FFFFFF',
              fontSize: portrait ? 32 : 38,
              fontWeight: 800,
              whiteSpace: 'nowrap',
            }}
          >
            Like &amp; Subscribe
          </div>
          <div
            data-r5-outro-cta="thanks"
            style={{
              padding: portrait ? '14px 32px' : '18px 40px',
              borderRadius: 999,
              backgroundColor: 'rgba(255, 255, 255, 0.14)',
              border: `2.5px solid ${R5_PALETTE.bg}`,
              color: R5_PALETTE.bg,
              fontSize: portrait ? 32 : 38,
              fontWeight: 800,
              whiteSpace: 'nowrap',
            }}
          >
            Cảm ơn bạn đã xem video!
          </div>
        </div>

        {portrait && mascotAssetPath ? (
          <div
            data-r5-outro-mascot="true"
            data-mascot-pose={mascotPose ?? ''}
            style={{
              marginTop: 8,
              width: creditText ? 190 : 220,
              height: creditText ? 220 : 260,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <Img
              aria-label="PYH mascot"
              src={staticFile(mascotAssetPath)}
              style={{width: '100%', height: '100%', objectFit: 'contain'}}
            />
          </div>
        ) : null}
      </div>

      {!portrait && mascotAssetPath && geom.mascotBox ? (
        <div
          data-r5-outro-mascot="true"
          data-mascot-pose={mascotPose ?? ''}
          style={{
            position: 'absolute',
            left: geom.mascotBox.left,
            top: geom.mascotBox.top,
            width: geom.mascotBox.width,
            height: geom.mascotBox.height,
            display: 'flex',
            alignItems: 'flex-end',
            justifyContent: 'center',
            opacity: contentOpacity,
          }}
        >
          <Img
            aria-label="PYH mascot"
            src={staticFile(mascotAssetPath)}
            style={{width: '100%', height: '100%', objectFit: 'contain', objectPosition: 'bottom center'}}
          />
        </div>
      ) : null}

      {creditText && geom.creditBox ? (
        <div
          data-r5-outro-credit="true"
          style={{
            position: 'absolute',
            left: geom.creditBox.left,
            top: geom.creditBox.top,
            width: geom.creditBox.width,
            height: geom.creditBox.height,
            padding: portrait ? '10px 18px' : '14px 24px',
            borderRadius: 16,
            backgroundColor: 'rgba(255, 255, 255, 0.10)',
            border: '2px solid rgba(110, 231, 231, 0.5)',
            boxSizing: 'border-box',
            display: 'flex',
            alignItems: 'center',
            overflow: 'hidden',
            opacity: contentOpacity,
          }}
        >
          <div
            style={{
              fontSize: portrait ? 20 : 24,
              fontWeight: 600,
              lineHeight: portrait ? 1.3 : 1.35,
              color: R5_PALETTE.bg,
              textAlign: portrait ? 'center' : 'left',
              width: '100%',
            }}
          >
            {creditText}
          </div>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};

export type R5ShotSceneProps = {
  scene: Scene;
  r5Contract?: R5Contract | null;
  assets?: readonly R5RevisionAsset[];
  creditAssets?: readonly R5RevisionAsset[];
  stageActions?: R5LeakStageActions;
  transition?: SceneTransitionProps;
  frame?: number;
  frameOffset?: number;
  suppressedIllustrationPaths?: ReadonlySet<string>;
};

/**
 * R5 production scene renderer.
 * - Routes strictly through R5_COMPONENT_REGISTRY (fail closed on unknown component or missing data).
 * - Renders a single primary viewpoint per shot with overlapping cross-fade at shot boundaries.
 * - Never renders burned-in captions or narration bands in 16:9; renders 9:16 captions while preserving word timings.
 */
export const R5ShotScene: React.FC<R5ShotSceneProps> = ({
  scene,
  r5Contract = null,
  assets: providedAssets,
  creditAssets,
  stageActions,
  frame: frameOverride,
  frameOffset = 0,
  suppressedIllustrationPaths,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frameOverride ?? currentFrame + frameOffset;
  const layout = useLayout();
  const portrait = isPortraitLayout(layout);

  const {shots, activeShot, activeIndex, previousShot, nextShot, anchorTransition} = resolveActiveR5Shot(
    scene,
    effectiveFrame,
  );

  const intraSceneSuppressedByShot = computeIntraSceneSuppressedMap(
    scene,
    shots,
    suppressedIllustrationPaths,
  );

  const renderer = R5_COMPONENT_REGISTRY[activeShot.component];
  const shotAssets = resolveShotAssets(scene, activeShot, providedAssets);
  const localShotFrame = Math.max(0, effectiveFrame - activeShot.start_frame);
  const inCrossfade = Boolean(previousShot && localShotFrame < R5_SHOT_CROSSFADE_FRAMES);
  const incomingOpacity = inCrossfade
    ? Number(r5EaseOut(localShotFrame / R5_SHOT_CROSSFADE_FRAMES).toFixed(4))
    : 1;
  const outgoingOpacity = inCrossfade
    ? Number((1 - incomingOpacity).toFixed(4))
    : 0;
  const hasMascot = Boolean(scene.visual_assets?.some((a) => a.role === 'mascot'));
  const isBrandOutro = scene.visual === 'brand_outro';
  const brandOutroWindow = isBrandOutro ? computeR5BrandOutroWindow(scene.duration_frames, shots) : null;
  const showBrandOutro = Boolean(brandOutroWindow && effectiveFrame >= brandOutroWindow.brandStartFrame);
  const brandOutroOpacity =
    showBrandOutro && brandOutroWindow
      ? brandOutroWindow.fadeFrames > 0
        ? Number(
            r5EaseOut(
              Math.max(0, effectiveFrame - brandOutroWindow.brandStartFrame) /
                brandOutroWindow.fadeFrames,
            ).toFixed(4),
          )
        : 1
      : 0;
  const brandOutroAsset = isBrandOutro
    ? (scene.visual_assets ?? []).find(
        (a) => a.role === 'brand' && isValidRelativeAssetPath(a.path),
      ) ?? null
    : null;
  const brandOutroMascot = isBrandOutro
    ? (scene.visual_assets ?? []).find(
        (a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path),
      ) ?? null
    : null;
  const outroCreditText = (() => {
    if (!showBrandOutro) return null;
    if (activeShot.component === 'CreditCard') {
      const merged: R5RevisionAsset[] = [];
      const seen = new Set<string>();
      for (const asset of [...shotAssets, ...(creditAssets ?? [])]) {
        if (!seen.has(asset.path)) {
          seen.add(asset.path);
          merged.push(asset);
        }
      }
      return buildCreditSummaryLine(activeShot, merged);
    }
    const activeCreditWindows = activeShot.text_windows.filter(
      (w) => w.kind === 'credit' && effectiveFrame >= w.start_frame && effectiveFrame < w.end_frame,
    );
    if (activeCreditWindows.length > 0) {
      return extractCreditWindowTexts([{text_windows: activeCreditWindows}]).join(' · ') || null;
    }
    return null;
  })();

  const element = renderer({
    scene,
    shot: activeShot,
    previousShot,
    nextShot,
    allShots: shots,
    layout,
    frame: effectiveFrame,
    assets: shotAssets,
    providedAssets,
    creditAssets,
    r5Contract,
    stageActions,
    suppressedIllustrationPaths,
    intraSceneSuppressedByShot,
  });

  const outgoingElement =
    inCrossfade && previousShot
      ? R5_COMPONENT_REGISTRY[previousShot.component]({
          scene,
          shot: previousShot,
          previousShot: activeIndex > 1 ? shots[activeIndex - 2] : null,
          nextShot: activeShot,
          allShots: shots,
          layout,
          frame: Math.max(previousShot.start_frame, previousShot.end_frame - 1),
          assets: resolveShotAssets(scene, previousShot, providedAssets),
          providedAssets,
          creditAssets,
          r5Contract,
          stageActions,
          suppressedIllustrationPaths,
          intraSceneSuppressedByShot,
        })
      : null;

  return (
    <AbsoluteFill
      data-r5-scene={scene.id}
      data-active-shot={activeShot.id}
      data-shot-kind={activeShot.kind}
      data-shot-component={activeShot.component}
      data-transition-anchor={anchorTransition}
      data-layout={portrait ? '9:16' : '16:9'}
      style={{
        backgroundColor: R5_PALETTE.bg,
        overflow: 'hidden',
        opacity: 1,
      }}
    >
      {inCrossfade && outgoingElement ? (
        <>
          <AbsoluteFill
            data-r5-transition-layer="outgoing"
            style={{opacity: outgoingOpacity}}
          >
            {outgoingElement}
          </AbsoluteFill>
          <AbsoluteFill
            data-r5-transition-layer="incoming"
            style={{opacity: incomingOpacity}}
          >
            {element}
          </AbsoluteFill>
        </>
      ) : (
        element
      )}
      {showBrandOutro ? (
        <R5BrandOutroCard
          layout={layout}
          brandAssetPath={brandOutroAsset?.path ?? null}
          mascotAssetPath={brandOutroMascot?.path ?? null}
          mascotPose={brandOutroMascot?.pose ?? null}
          creditText={outroCreditText}
          opacity={brandOutroOpacity}
        />
      ) : null}
      {shouldRenderCaptions(layout) ? (
        <Captions
          variant="shorts"
          hasMascot={hasMascot}
          text={scene.narration}
          words={
            frameOffset > 0 && scene.words
              ? scene.words
                  .filter((w) => w.end_frame > frameOffset)
                  .map((w) => ({
                    ...w,
                    start_frame: Math.max(0, w.start_frame - frameOffset),
                    end_frame: Math.max(1, w.end_frame - frameOffset),
                  }))
              : scene.words
          }
          durationInFrames={Math.max(1, scene.duration_frames - frameOffset)}
        />
      ) : null}
    </AbsoluteFill>
  );
};
