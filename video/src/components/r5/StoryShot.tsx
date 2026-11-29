import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import type {Box} from '../../layout';
import type {MascotPose} from '../../style/pyhStyle';
import type {ResolvedR5Shot} from '../../types';
import {
  isPortraitLayout,
  R5_MAX_SIMULTANEOUS_LABELS,
  R5_PALETTE,
  r5Clamp01,
  r5EaseOut,
  r5Lerp,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
  type R5RevisionAsset,
} from './ScaleChain';
import {isValidRelativeAssetPath} from './TakeawayCard';

export type StoryShotMascot = {
  assetPath: string;
  pose: MascotPose;
};

export type StoryShotBrandAsset = {
  assetPath: string;
};

export type StoryShotSceneVisual = {
  assetPath: string;
};

export type StoryShotProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  assets: readonly R5RevisionAsset[];
  sceneVisual?: StoryShotSceneVisual | null;
  mascot?: StoryShotMascot | null;
  brandAsset?: StoryShotBrandAsset | null;
  frame?: number;
};

export type StoryShotLabelBox = {
  id: string;
  text: string;
  claimIds: readonly string[];
  box: Box;
};

export type StoryShotCreditBox = {
  text: string;
  claimIds: readonly string[];
  box: Box;
};

export type StoryShotGeometry = {
  mode: 'asset' | 'mascot';
  isSceneVisual: boolean;
  resolvedAssetPath: string | null;
  resolvedAsset: R5RevisionAsset | null;
  stageBox: Box;
  mascotBox: Box | null;
  brandBox: Box | null;
  creditBox: StoryShotCreditBox | null;
  motion: {
    scale: number;
    tx: number;
    ty: number;
    rotateDeg: number;
    opacity: number;
  };
  labelBoxes: StoryShotLabelBox[];
};

const LABEL_PILL_HEIGHT = 48;
const LABEL_PILL_MAX_WIDTH = 340;
const OUTER_MARGIN_LANDSCAPE = 64;
const OUTER_MARGIN_PORTRAIT = 48;

const matchLicensedAsset = (
  shot: ResolvedR5Shot,
  assets: readonly R5RevisionAsset[],
): R5RevisionAsset | null => {
  if (shot.asset_paths.length === 0 || assets.length === 0) {
    return null;
  }
  const byPath = new Map(assets.map((a) => [a.path, a]));
  for (const path of shot.asset_paths) {
    const found = byPath.get(path);
    if (found) {
      return found;
    }
  }
  return null;
};

export const computeStoryShotGeometry = (
  props: Pick<
    StoryShotProps,
    'shot' | 'layout' | 'assets' | 'sceneVisual' | 'mascot' | 'brandAsset' | 'frame'
  >,
): StoryShotGeometry => {
  const layout = resolveR5Layout(props.layout);
  const portrait = isPortraitLayout(layout);
  const duration = Math.max(1, props.shot.end_frame - props.shot.start_frame);
  const rawFrame = props.frame ?? props.shot.start_frame;
  const localFrame = Math.max(0, Math.min(duration, rawFrame - props.shot.start_frame));
  const progress = r5Clamp01(localFrame / duration);
  const opacity = Number((0.92 + 0.08 * r5EaseOut(localFrame / 10)).toFixed(3));

  const resolvedAsset = matchLicensedAsset(props.shot, props.assets);
  const validSceneVisual =
    !resolvedAsset && props.sceneVisual && isValidRelativeAssetPath(props.sceneVisual.assetPath)
      ? props.sceneVisual
      : null;
  const hasMascot = Boolean(props.mascot && isValidRelativeAssetPath(props.mascot.assetPath));
  if (!resolvedAsset && !validSceneVisual && !hasMascot) {
    throw new Error(
      `StoryShot (${props.shot.id}) requires at least one licensed asset or a scene mascot`,
    );
  }

  const mainVisualPath = resolvedAsset?.path ?? validSceneVisual?.assetPath ?? null;
  const isSceneVisual = Boolean(validSceneVisual && !resolvedAsset);
  const mode: 'asset' | 'mascot' = mainVisualPath ? 'asset' : 'mascot';
  const hasBrand = Boolean(props.brandAsset && isValidRelativeAssetPath(props.brandAsset.assetPath));
  const portraitBottom = r5PortraitContentBottom(layout);

  const stageBox: Box = portrait
    ? {
        left: OUTER_MARGIN_PORTRAIT,
        top: 120,
        width: layout.frame.width - OUTER_MARGIN_PORTRAIT * 2,
        height: Math.max(480, portraitBottom - 120 - 24),
      }
    : {
        left: OUTER_MARGIN_LANDSCAPE,
        top: 60,
        width: layout.frame.width - OUTER_MARGIN_LANDSCAPE * 2,
        height: layout.frame.height - 120,
      };

  let brandBox: Box | null = null;
  if (hasBrand) {
    if (mode === 'mascot') {
      const brandWidth = portrait ? 260 : 300;
      const brandHeight = portrait ? 96 : 112;
      brandBox = {
        left: Math.round(stageBox.left + (stageBox.width - brandWidth) / 2),
        top: stageBox.top + (portrait ? 20 : 28),
        width: brandWidth,
        height: brandHeight,
      };
    } else {
      const brandWidth = portrait ? 200 : 220;
      const brandHeight = portrait ? 76 : 84;
      brandBox = {
        left: stageBox.left + stageBox.width - brandWidth - 24,
        top: stageBox.top + 24,
        width: brandWidth,
        height: brandHeight,
      };
    }
  }

  let mascotBox: Box | null = null;
  if (mode === 'mascot') {
    const reservedTop = brandBox ? brandBox.top + brandBox.height + 24 - stageBox.top : 0;
    const availableHeight = Math.max(320, stageBox.height - reservedTop - (brandBox ? 76 : 0));
    const mascotHeight = portrait
      ? Math.min(hasBrand ? 560 : 720, Math.max(320, Math.round(availableHeight * (hasBrand ? 0.82 : 0.7))))
      : hasBrand
        ? Math.min(540, availableHeight)
        : 640;
    const mascotWidth = Math.round(mascotHeight * 0.78);
    mascotBox = {
      left: Math.round(stageBox.left + (stageBox.width - mascotWidth) / 2),
      top: brandBox
        ? Math.min(
            stageBox.top + reservedTop + Math.max(0, Math.round((availableHeight - mascotHeight) / 2)),
            (portrait ? portraitBottom : stageBox.top + stageBox.height) - mascotHeight - 16,
          )
        : Math.round(stageBox.top + (stageBox.height - mascotHeight) / 2),
      width: mascotWidth,
      height: mascotHeight,
    };
  } else if (hasMascot) {
    const mascotHeight = portrait ? 200 : 240;
    const mascotWidth = Math.round(mascotHeight * 0.78);
    mascotBox = {
      left: stageBox.left + stageBox.width - mascotWidth - (portrait ? 16 : 24),
      top: stageBox.top + stageBox.height - mascotHeight - 16,
      width: mascotWidth,
      height: mascotHeight,
    };
  }

  // Pure frame-driven storytelling motion: slow push-in/pan for assets, gentle breath/tilt for mascot.
  const motion =
    mode === 'asset'
      ? {
          scale: r5Lerp(1.0, 1.07, progress),
          tx: r5Lerp(portrait ? -10 : -18, portrait ? 10 : 18, progress),
          ty: r5Lerp(6, -6, progress),
          rotateDeg: 0,
          opacity,
        }
      : {
          scale: 1 + Math.sin(localFrame * 0.08) * 0.015,
          tx: 0,
          ty: Math.sin(localFrame * 0.08) * 5,
          rotateDeg: Math.sin(localFrame * 0.05) * 1.4,
          opacity,
        };

  const activeLabels = props.shot.text_windows
    .filter((w) => w.kind === 'label' && rawFrame >= w.start_frame && rawFrame < w.end_frame)
    .slice(0, R5_MAX_SIMULTANEOUS_LABELS);

  const labelBoxes: StoryShotLabelBox[] = activeLabels.map((win, idx) => {
    const pillWidth = Math.min(LABEL_PILL_MAX_WIDTH, stageBox.width - 48);
    const left = stageBox.left + 24;
    const top = stageBox.top + 24 + idx * (LABEL_PILL_HEIGHT + 12);
    return {
      id: `${props.shot.id}-label-${idx}`,
      text: win.text,
      claimIds: win.claim_ids,
      box: {
        left,
        top: Math.min(top, (portrait ? portraitBottom : layout.frame.height - 60) - LABEL_PILL_HEIGHT),
        width: pillWidth,
        height: LABEL_PILL_HEIGHT,
      },
    };
  });

  const activeCredit =
    props.shot.text_windows.find(
      (w) => w.kind === 'credit' && rawFrame >= w.start_frame && rawFrame < w.end_frame,
    ) ?? null;

  const creditBox: StoryShotCreditBox | null = activeCredit
    ? {
        text: activeCredit.text,
        claimIds: activeCredit.claim_ids,
        box: {
          left: Math.round(stageBox.left + (stageBox.width - Math.min(820, stageBox.width - 48)) / 2),
          top: Math.min(
            stageBox.top + stageBox.height - 64,
            (portrait ? portraitBottom : layout.frame.height - 60) - 56,
          ),
          width: Math.min(820, stageBox.width - 48),
          height: 48,
        },
      }
    : null;

  return {
    mode,
    isSceneVisual,
    resolvedAssetPath: mainVisualPath,
    resolvedAsset,
    stageBox,
    mascotBox,
    brandBox,
    creditBox,
    motion,
    labelBoxes,
  };
};

/**
 * Pure storytelling R5 shot (narration + visual, no slide text/data).
 * Priority: licensed asset in shot.asset_paths (slow push-in/pan) -> declared scene visual (slow push-in/pan, with optional mascot corner badge) -> scene mascot (gentle breath/tilt).
 * Never renders an empty frame; fails closed if none of licensed asset, scene visual, or mascot is available.
 */
export const StoryShot: React.FC<StoryShotProps> = ({
  shot,
  layout: layoutInput,
  assets,
  sceneVisual = null,
  mascot = null,
  brandAsset = null,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  const geom = computeStoryShotGeometry({
    shot,
    layout,
    assets,
    sceneVisual,
    mascot,
    brandAsset,
    frame: effectiveFrame,
  });

  const haloSize = portrait ? 680 : 760;
  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);

  return (
    <AbsoluteFill
      data-r5-component="StoryShot"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-story-mode={geom.mode}
      data-story-scene-visual={geom.isSceneVisual ? 'true' : undefined}
      data-asset-path={geom.resolvedAssetPath ?? ''}
      data-asset-author={geom.resolvedAsset?.author ?? ''}
      data-asset-license={geom.resolvedAsset?.license ?? ''}
      data-mascot-pose={geom.mascotBox ? mascot?.pose ?? '' : ''}
      style={{
        backgroundColor: R5_PALETTE.bg,
        backgroundImage:
          'radial-gradient(circle at 50% 44%, #FFFFFF 0%, #F7F4EC 62%, #EFECE2 100%)',
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      {geom.mode === 'asset' && geom.resolvedAssetPath ? (
        <div
          data-story-asset-stage="true"
          style={{
            position: 'absolute',
            left: geom.stageBox.left,
            top: geom.stageBox.top,
            width: geom.stageBox.width,
            height: geom.stageBox.height,
            borderRadius: 28,
            overflow: 'hidden',
            backgroundColor: R5_PALETTE.surface,
            boxShadow: '0 14px 36px rgba(18, 48, 74, 0.08)',
            opacity: geom.motion.opacity,
          }}
        >
          <Img
            data-story-asset-img="true"
            src={staticFile(geom.resolvedAssetPath)}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
              transform: `translate(${geom.motion.tx.toFixed(2)}px, ${geom.motion.ty.toFixed(2)}px) scale(${geom.motion.scale.toFixed(4)})`,
              transformOrigin: '50% 50%',
            }}
          />
        </div>
      ) : null}

      {geom.mode === 'asset' && mascot && geom.mascotBox ? (
        <div
          data-story-mascot="true"
          data-story-mascot-badge="true"
          data-mascot-pose={mascot.pose}
          style={{
            position: 'absolute',
            left: geom.mascotBox.left,
            top: geom.mascotBox.top,
            width: geom.mascotBox.width,
            height: geom.mascotBox.height,
            opacity: geom.motion.opacity,
            transform: `translateY(${(Math.sin(localFrame * 0.08) * 3).toFixed(2)}px)`,
            filter: 'drop-shadow(0 8px 18px rgba(18, 48, 74, 0.22))',
          }}
        >
          <Img
            src={staticFile(mascot.assetPath)}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
              objectPosition: 'bottom center',
            }}
          />
        </div>
      ) : null}

      {geom.mode === 'mascot' && mascot && geom.mascotBox ? (
        <div
          data-story-mascot-stage="true"
          style={{
            position: 'absolute',
            left: geom.stageBox.left,
            top: geom.stageBox.top,
            width: geom.stageBox.width,
            height: geom.stageBox.height,
            overflow: 'hidden',
            opacity: geom.motion.opacity,
          }}
        >
          <div
            aria-hidden="true"
            style={{
              position: 'absolute',
              left: '50%',
              top: '50%',
              width: haloSize,
              height: haloSize,
              marginLeft: -haloSize / 2,
              marginTop: -haloSize / 2,
              borderRadius: '50%',
              backgroundColor: 'rgba(24, 166, 166, 0.07)',
              border: '3px solid rgba(24, 166, 166, 0.16)',
            }}
          />
          <div
            data-story-mascot="true"
            data-mascot-pose={mascot.pose}
            style={{
              position: 'absolute',
              left: geom.mascotBox.left - geom.stageBox.left,
              top: geom.mascotBox.top - geom.stageBox.top,
              width: geom.mascotBox.width,
              height: geom.mascotBox.height,
              transform: `translateY(${geom.motion.ty.toFixed(2)}px) scale(${geom.motion.scale.toFixed(4)}) rotate(${geom.motion.rotateDeg.toFixed(2)}deg)`,
              transformOrigin: '50% 80%',
              filter: 'drop-shadow(0 12px 24px rgba(18, 48, 74, 0.18))',
            }}
          >
            <Img
              src={staticFile(mascot.assetPath)}
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'contain',
                objectPosition: 'bottom center',
              }}
            />
          </div>
        </div>
      ) : null}

      {brandAsset && geom.brandBox ? (
        <div
          data-story-brand-logo="true"
          data-brand-asset-path={brandAsset.assetPath}
          style={{
            position: 'absolute',
            left: geom.brandBox.left,
            top: geom.brandBox.top,
            width: geom.brandBox.width,
            height: geom.brandBox.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '10px 18px',
            borderRadius: 20,
            backgroundColor: 'rgba(255, 255, 255, 0.94)',
            border: `2.5px solid ${R5_PALETTE.navy}`,
            boxShadow: '0 8px 20px rgba(18, 48, 74, 0.12)',
            boxSizing: 'border-box',
            opacity: geom.motion.opacity,
          }}
        >
          <Img
            src={staticFile(brandAsset.assetPath)}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
            }}
          />
        </div>
      ) : null}

      {geom.creditBox ? (
        <div
          data-story-credit="true"
          data-claim-ids={geom.creditBox.claimIds.join(',')}
          style={{
            position: 'absolute',
            left: geom.creditBox.box.left,
            top: geom.creditBox.box.top,
            width: geom.creditBox.box.width,
            minHeight: geom.creditBox.box.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '8px 20px',
            borderRadius: 999,
            backgroundColor: 'rgba(18, 48, 74, 0.92)',
            color: R5_PALETTE.bg,
            fontSize: portrait ? 22 : 22,
            fontWeight: 700,
            boxSizing: 'border-box',
            opacity: geom.motion.opacity,
          }}
        >
          <span>{geom.creditBox.text}</span>
        </div>
      ) : null}

      {geom.labelBoxes.map((label) => (
        <div
          key={label.id}
          data-story-label={label.id}
          data-claim-ids={label.claimIds.join(',')}
          style={{
            position: 'absolute',
            left: label.box.left,
            top: label.box.top,
            maxWidth: label.box.width,
            height: label.box.height,
            display: 'inline-flex',
            alignItems: 'center',
            gap: 10,
            padding: '6px 18px',
            borderRadius: 999,
            backgroundColor: 'rgba(247, 244, 236, 0.96)',
            border: `3px solid ${R5_PALETTE.navy}`,
            boxShadow: '0 6px 16px rgba(18, 48, 74, 0.12)',
            fontSize: portrait ? 24 : 26,
            fontWeight: 800,
            color: R5_PALETTE.navy,
            boxSizing: 'border-box',
            whiteSpace: 'nowrap',
            opacity: geom.motion.opacity,
          }}
        >
          <span
            style={{
              width: 12,
              height: 12,
              borderRadius: 6,
              backgroundColor: R5_PALETTE.teal,
              flexShrink: 0,
            }}
          />
          <span>{label.text}</span>
        </div>
      ))}
    </AbsoluteFill>
  );
};
