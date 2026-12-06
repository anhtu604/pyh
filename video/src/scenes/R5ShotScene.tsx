import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../fonts';
import {assertNoR5TabLayout} from '../components/AuthoredPanels';
import {Captions, shouldRenderCaptions} from '../components/Captions';
import {CreditCard} from '../components/r5/CreditCard';
import {
  ReferenceDistribution,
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
import {
  isValidRelativeAssetPath,
  TakeawayCard,
  type TakeawayMascotConfig,
  type TakeawayStageVisual,
} from '../components/r5/TakeawayCard';
import {VnLabSheet, type VnLabRow} from '../components/r5/VnLabSheet';
import {localizeTierLabel} from '../components/r5/tierLabels';
import {ZoomChain, type ZoomAnchor, type ZoomLandmark} from '../components/r5/ZoomChain';
import {useLayout, type FrameLayout} from '../layout';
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
  r5Contract?: R5Contract | null;
  stageActions?: R5LeakStageActions;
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

const resolveScaleChainActiveTierId = (
  shot: ResolvedR5Shot,
  tiers: readonly ScaleTier[],
  frame: number,
): string => {
  const hasExplicitScaleBar = shot.text_windows.some((w) => w.kind === 'scale_bar');
  const tierInList = Boolean(shot.tier && tiers.some((t) => t.id === shot.tier));
  if (hasExplicitScaleBar && !tierInList) {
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
  return shot.tier ?? tiers[0].id;
};

const renderScaleChain: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  assertShotValid(scene, shot, allShots, assets);
  const tiers = extractTiers(shot, allShots);
  return (
    <ScaleChain
      shot={shot}
      layout={layout}
      assets={assets}
      tiers={tiers}
      activeTierId={resolveScaleChainActiveTierId(shot, tiers, frame)}
      anatomy={scene.anatomy ?? null}
      frame={frame}
    />
  );
};

const renderZoomChain: R5ShotRenderer = ({
  scene,
  shot,
  previousShot,
  nextShot,
  allShots,
  layout,
  assets,
  frame,
}) => {
  assertShotValid(scene, shot, allShots, assets);
  const tier = shot.tier!;
  const labelWindows = shot.text_windows.filter((w) => w.kind === 'label');
  const landmarks: ZoomLandmark[] =
    labelWindows.length > 0
      ? labelWindows.map((w, idx) => ({
          id: `${shot.id}-lm-${idx}`,
          label: w.text,
          x: Math.min(0.78, 0.28 + idx * 0.24),
          y: Math.min(0.78, 0.34 + idx * 0.22),
          claimIds: w.claim_ids,
          startFrame: w.start_frame,
          endFrame: w.end_frame,
        }))
      : shot.actions.map((action, idx) => ({
          id: `${shot.id}-action-lm-${idx}`,
          label: action.compartment,
          x: Math.min(0.78, 0.3 + idx * 0.22),
          y: Math.min(0.78, 0.36 + idx * 0.2),
          claimIds: [],
          startFrame: action.start_frame,
          endFrame: action.end_frame,
        }));

  const fromTierId = previousShot?.tier ?? tier;
  const toTierId = nextShot?.tier ?? tier;
  const fromAnchor: ZoomAnchor = {tierId: fromTierId, x: 0.38, y: 0.46};
  const toAnchor: ZoomAnchor = {tierId: toTierId, x: 0.62, y: 0.54, radius: 48};

  const baseTiers = extractTiers(shot, allShots);
  const hasExplicitScaleBar = shot.text_windows.some((w) => w.kind === 'scale_bar');
  const tiers: ScaleTier[] = [...baseTiers];
  if (!hasExplicitScaleBar) {
    const tierIds = new Set(baseTiers.map((t) => t.id));
    for (const required of [fromTierId, toTierId]) {
      if (!tierIds.has(required)) {
        tierIds.add(required);
        tiers.push({id: required, label: localizeTierLabel(required)});
      }
    }
  }

  return (
    <ZoomChain
      shot={shot}
      layout={layout}
      assets={assets}
      fromAnchor={fromAnchor}
      toAnchor={toAnchor}
      landmarks={landmarks}
      tiers={tiers}
      frame={frame}
    />
  );
};

const renderTakeawayCard: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  assertShotValid(scene, shot, allShots, assets);
  const candidates = shot.text_windows.filter(
    (w) => w.kind === 'takeaway' || w.kind === 'question',
  );
  const active =
    candidates.find((w) => frame >= w.start_frame && frame < w.end_frame) ?? candidates[0];
  const mascot = resolveMascotForShot(scene);
  const illustration = assets.find((asset) => asset.path.startsWith('assets/illustrations/'));
  const stageVisual = resolveSceneStageVisual(scene, shot)
    ?? (illustration ? {assetPath: illustration.path} : null);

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

const renderReferenceDistribution: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  // action.outcome is a machine id (lam_ro_y_chinh_1); never put it on screen.
  assertShotValid(scene, shot, allShots, assets);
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
      frame={frame}
    />
  );
};

const renderCreditCard: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  assertShotValid(scene, shot, allShots, assets);
  const creditAssets = [...assets];
  let effectiveShot = shot;
  if (scene.visual === 'brand_outro') {
    const {brandStartFrame} = computeR5BrandOutroWindow(scene.duration_frames);
    if (brandStartFrame > shot.start_frame && shot.end_frame > brandStartFrame) {
      effectiveShot = {...shot, end_frame: brandStartFrame};
    }
  }

  return (
    <CreditCard
      shot={effectiveShot}
      layout={layout}
      assets={creditAssets}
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

const renderStoryShot: R5ShotRenderer = ({scene, shot, allShots, layout, assets, frame}) => {
  const sceneVisual = resolveSceneStageVisual(scene, shot);
  assertShotValid(scene, shot, allShots, assets);
  const mascotAsset = (scene.visual_assets ?? []).find(
    (a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path),
  );
  const mascot: StoryShotMascot | null = mascotAsset
    ? {assetPath: mascotAsset.path, pose: mascotAsset.pose ?? 'explain'}
    : null;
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
  const shots: ResolvedR5Shot[] = rawShots.map(normalizeResolvedShot);

  for (let i = 0; i < shots.length; i++) {
    const shot = shots[i];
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
    if (i > 0 && shot.start_frame < shots[i - 1].end_frame) {
      failShot(
        scene.id,
        shot.id,
        `overlapping shot interval [${shot.start_frame}, ${shot.end_frame}) after ${shots[i - 1].id}`,
      );
    }
    for (const win of shot.text_windows) {
      if (win.text.includes('\t')) {
        failShot(scene.id, shot.id, 'R5 text_window forbids tab layout');
      }
    }
  }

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
 */
export const computeR5BrandOutroWindow = (durationFrames: number): R5BrandOutroWindow => {
  const safeDuration = Math.max(1, Math.floor(durationFrames));
  const holdFrames =
    safeDuration >= 150
      ? R5_BRAND_OUTRO_PREFERRED_HOLD_FRAMES
      : safeDuration >= 100
        ? R5_BRAND_OUTRO_MIN_HOLD_FRAMES + R5_BRAND_OUTRO_FADE_FRAMES
        : Math.min(safeDuration, R5_BRAND_OUTRO_MIN_HOLD_FRAMES);
  const brandStartFrame = Math.max(0, safeDuration - holdFrames);
  const fadeFrames = brandStartFrame === 0 ? 0 : Math.min(R5_BRAND_OUTRO_FADE_FRAMES, holdFrames);
  return {brandStartFrame, holdFrames, fadeFrames};
};

const R5BrandOutroCard: React.FC<{
  layout: FrameLayout;
  brandAssetPath: string | null;
  mascotAssetPath: string | null;
  mascotPose?: string | null;
  opacity: number;
}> = ({layout, brandAssetPath, mascotAssetPath, mascotPose, opacity}) => {
  const portrait = isPortraitLayout(layout);
  const contentBottom = portrait ? r5PortraitContentBottom(layout) : layout.frame.height - 60;
  const centerTop = portrait ? 120 : 60;
  const centerHeight = portrait
    ? Math.max(420, contentBottom - centerTop - 72)
    : layout.frame.height - 160;

  return (
    <AbsoluteFill
      data-r5-brand-outro="true"
      data-layout={portrait ? '9:16' : '16:9'}
      style={{
        backgroundColor: R5_PALETTE.bg,
        color: R5_PALETTE.navy,
        fontFamily: FONT_FAMILY,
        opacity,
        overflow: 'hidden',
      }}
    >
      <div
        style={{
          position: 'absolute',
          left: 60,
          right: 60,
          top: centerTop,
          height: centerHeight,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        {brandAssetPath ? (
          <div
            data-r5-outro-logo="true"
            data-brand-asset-path={brandAssetPath}
            style={{
              width: portrait ? 480 : 540,
              height: portrait ? 190 : 214,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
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
          data-r5-outro-accent="true"
          style={{
            width: portrait ? 150 : 180,
            height: 6,
            borderRadius: 3,
            backgroundColor: R5_PALETTE.teal,
            marginTop: brandAssetPath ? (portrait ? 24 : 28) : 0,
            marginBottom: portrait ? 20 : 24,
          }}
        />
        <div
          data-r5-outro-channel-name="true"
          style={{
            fontSize: portrait ? 46 : 56,
            fontWeight: 800,
            color: R5_PALETTE.navy,
            letterSpacing: '-0.01em',
            lineHeight: 1.2,
            textAlign: 'center',
          }}
        >
          {R5_BRAND_OUTRO_CHANNEL_NAME}
        </div>
        {portrait && mascotAssetPath ? (
          <div
            data-r5-outro-mascot="true"
            data-mascot-pose={mascotPose ?? ''}
            style={{
              marginTop: 28,
              width: 240,
              height: 290,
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

      {!portrait && mascotAssetPath ? (
        <div
          data-r5-outro-mascot="true"
          data-mascot-pose={mascotPose ?? ''}
          style={{
            position: 'absolute',
            left: 96,
            bottom: 96,
            width: 260,
            height: 320,
            display: 'flex',
            alignItems: 'flex-end',
            justifyContent: 'center',
          }}
        >
          <Img
            aria-label="PYH mascot"
            src={staticFile(mascotAssetPath)}
            style={{width: '100%', height: '100%', objectFit: 'contain', objectPosition: 'bottom center'}}
          />
        </div>
      ) : null}

      <div
        data-r5-outro-disclaimer="true"
        style={{
          position: 'absolute',
          left: 64,
          right: 64,
          top: portrait ? contentBottom - 56 : undefined,
          bottom: portrait ? undefined : 48,
          textAlign: 'center',
          fontSize: portrait ? 18 : 20,
          fontWeight: 600,
          color: R5_PALETTE.muted,
          lineHeight: 1.35,
        }}
      >
        {R5_BRAND_OUTRO_DISCLAIMER}
      </div>
    </AbsoluteFill>
  );
};

export type R5ShotSceneProps = {
  scene: Scene;
  r5Contract?: R5Contract | null;
  assets?: readonly R5RevisionAsset[];
  stageActions?: R5LeakStageActions;
  transition?: SceneTransitionProps;
  frame?: number;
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
  stageActions,
  frame: frameOverride,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frameOverride ?? currentFrame;
  const layout = useLayout();
  const portrait = isPortraitLayout(layout);

  const {shots, activeShot, activeIndex, previousShot, nextShot, anchorTransition} = resolveActiveR5Shot(
    scene,
    effectiveFrame,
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
  const brandOutroWindow = isBrandOutro ? computeR5BrandOutroWindow(scene.duration_frames) : null;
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

  const element = renderer({
    scene,
    shot: activeShot,
    previousShot,
    nextShot,
    allShots: shots,
    layout,
    frame: effectiveFrame,
    assets: shotAssets,
    r5Contract,
    stageActions,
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
          r5Contract,
          stageActions,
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
          opacity={brandOutroOpacity}
        />
      ) : null}
      {shouldRenderCaptions(layout) ? (
        <Captions
          variant="shorts"
          hasMascot={hasMascot}
          text={scene.narration}
          words={scene.words}
          durationInFrames={scene.duration_frames}
        />
      ) : null}
    </AbsoluteFill>
  );
};
